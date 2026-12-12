"""Trusted coordinator. One project, one SQLite journal and one active service."""
from contextlib import contextmanager
import hashlib
import json
import re
import sqlite3
import time
import uuid


def encode(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(x):
    return hashlib.sha256(encode(x).encode()).hexdigest()


class Denied(Exception):
    pass


def require(condition, reason="binding"):
    if not condition:
        raise Denied(reason)


def key(c):
    return digest({k: c[k] for k in ("attempt", "step", "runId")})


def binding(c, cfg):
    require(c["project"] == cfg["project"] and c["workflow"] == cfg["workflow"])
    require(c["knowledge"] == cfg["knowledge"], "knowledge")
    require(c["requester"] > 0)
    require(c["revision"] > 0 and c["actor"] > 0 and c["issue"])
    for field in ("input", "definition"):
        require(re.fullmatch("[a-f0-9]{64}", c[field]))
    require(len(c["repos"]) == len(cfg["repos"]) == 2)
    require({r["id"] for r in c["repos"]} == set(cfg["repos"]))
    for r in c["repos"]:
        require(r["base"] == cfg["repos"][r["id"]]["base"], "branch")
    return dict(tenant=cfg["tenant"], policy=digest(cfg), **{
        k: c[k] for k in ("project", "issue", "workflow", "actor", "requester", "revision", "definition", "input")
    })


SCHEMA = """
CREATE TABLE IF NOT EXISTS grants(
 id TEXT PRIMARY KEY, spec TEXT, body TEXT, run TEXT UNIQUE, expires INTEGER, revoked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS decisions(
 kind TEXT, target TEXT, actor TEXT, expires INTEGER, approved INTEGER, at INTEGER,
 PRIMARY KEY(kind,target));
CREATE TABLE IF NOT EXISTS jobs(
 id TEXT PRIMARY KEY, run TEXT, step TEXT, request TEXT, status TEXT, result TEXT,
 started INTEGER, finished INTEGER);
CREATE TABLE IF NOT EXISTS manifests(id TEXT PRIMARY KEY, body TEXT);
CREATE TABLE IF NOT EXISTS events(
 seq INTEGER PRIMARY KEY, at INTEGER, kind TEXT, body TEXT, prev TEXT, hash TEXT);
CREATE TABLE IF NOT EXISTS inbox(
 id TEXT PRIMARY KEY, run TEXT, source TEXT, payload TEXT, at INTEGER);
CREATE TABLE IF NOT EXISTS cards(
 id TEXT PRIMARY KEY, binding TEXT, expires INTEGER, signer INTEGER);
CREATE TABLE IF NOT EXISTS alerts(
 id TEXT PRIMARY KEY, run TEXT, kind TEXT, status TEXT, lease TEXT, deadline INTEGER);
CREATE INDEX IF NOT EXISTS jobs_phase ON jobs(run,step);
"""


def audit(db, kind, body):
    prev = db.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    data = [int(time.time()), kind, encode(body), prev[0] if prev else ""]
    db.execute("INSERT INTO events(at,kind,body,prev,hash) VALUES(?,?,?,?,?)", (*data, digest(data)))


class Journal:
    def __init__(self, path, cfg):
        self.cfg = cfg
        self.path = path
        with self.tx() as db:
            db.executescript(SCHEMA)
            # No blind resend after a lost remote acknowledgement.
            for (k,) in db.execute("SELECT id FROM jobs WHERE status='PENDING'").fetchall():
                self.finish(db, k, "UNKNOWN", {"reason": "restart"})

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def authorize(self, c):
        spec = binding(c, self.cfg)
        h = digest(spec)
        now = int(time.time())
        with self.tx() as db:
            row = db.execute("SELECT id FROM grants WHERE spec=? AND run IS NULL AND revoked=0 AND expires>? ORDER BY rowid DESC LIMIT 1", (h, now)).fetchone()
            grant = row[0] if row else digest([h, uuid.uuid4().hex])
            if not row:
                db.execute("INSERT INTO grants(id,spec,body,expires) VALUES(?,?,?,?)",
                           (grant, h, encode(spec), now+self.cfg["ttl"]))
                audit(db, "requested", [grant, spec])
            ok = self.allowed(db, "execute", grant)
            return dict(ref=grant, grant=grant if ok else "", status="PASSED" if ok else "APPROVAL_REQUIRED")

    def allowed(self, db, kind, target):
        return bool(db.execute("SELECT 1 FROM decisions WHERE kind=? AND target=? AND expires>? AND approved=1",
                               (kind, target, time.time())).fetchone())

    def decide(self, actor, role, body):
        kind, target = body["kind"], body["target"]
        require(role == {"execute": "owner", "merge": "reviewer", "accept": "customer", "revoke": "owner"}[kind])
        require(type(body["approve"]) is bool)
        now = int(time.time())
        with self.tx() as db:
            if kind in ("execute", "revoke"):
                require(db.execute("SELECT 1 FROM grants WHERE id=? AND expires>? AND revoked=0", (target, now)).fetchone())
                if kind == "revoke" or not body["approve"]:
                    db.execute("UPDATE grants SET revoked=1 WHERE id=?", (target,))
            else:
                phase = {"merge": "candidate", "accept": "merged"}[kind]
                require(db.execute("SELECT 1 FROM jobs WHERE step=? AND status='PASSED' AND json_extract(result,'$.digest')=?",
                                   (phase, target)).fetchone())
            db.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?)",
                       (kind, target, actor, now+self.cfg["ttl"], int(body["approve"]), now))
            audit(db, "decision", [actor, body])
        return dict(ref=target, status="RECORDED")

    def live(self, db, c):
        row = db.execute("SELECT spec,run FROM grants WHERE id=? AND revoked=0 AND expires>?",
                         (c["grant"], time.time())).fetchone()
        require(row and row[0] == digest(binding(c, self.cfg)) and self.allowed(db, "execute", c["grant"]), "authorization")
        require(row[1] == c["runId"] or (row[1] is None and c["step"] == "scope"), "run")
        if row[1] is None:
            db.execute("UPDATE grants SET run=? WHERE id=?", (c["runId"], c["grant"]))

    def submit(self, c, k):
        require(k == key(c) and re.fullmatch(r"run-\d+", c["runId"]) and c["attempt"] > 0)
        require(c["step"] in "scope impact design test implement review candidate mergeApproval merged accept archive".split())
        with self.tx() as db:
            self.live(db, c)
            old = db.execute("SELECT request FROM jobs WHERE id=?", (k,)).fetchone()
            if old:
                require(old[0] == encode(c), "idempotency_conflict")
                return False
            if c["step"] in ("candidate", "merged", "archive"):
                require(not db.execute("SELECT 1 FROM jobs WHERE run=? AND status IN ('PENDING','UNKNOWN')", (c["runId"],)).fetchone(), "reconcile")
            db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,NULL)", (k,c["runId"],c["step"],encode(c),"PENDING","{}",int(time.time())))
            audit(db,"received",[k,c])
            return True

    def finish(self, db, k, status, evidence):
        n = db.execute("UPDATE jobs SET status=?,result=?,finished=? WHERE id=? AND status='PENDING'",
                       (status, encode(evidence), int(time.time()), k)).rowcount
        require(n == 1)
        audit(db, status, [k, evidence])

    def read(self, k):
        with self.tx() as db:
            row = db.execute("SELECT status,result FROM jobs WHERE id=?", (k,)).fetchone()
            require(row)
            return dict(status=row[0], ref=k, evidence=json.loads(row[1]))

    def previous(self, db, run, phase):
        row = db.execute("SELECT status,result FROM jobs WHERE run=? AND step=? ORDER BY rowid DESC LIMIT 1", (run,phase)).fetchone()
        require(row and row[0]=="PASSED", "missing_evidence")
        data = json.loads(row[1])
        require(time.time()-data["time"] < self.cfg["ttl"], "stale")
        return data

    def perform(self, c, remote):
        k, step = key(c), c["step"]
        status, result = "PASSED", {"policy":digest(self.cfg),"knowledge":self.cfg["knowledge"]}
        try:
            with self.tx() as db:
                self.live(db,c)
                prior = None
                if step in ("archive", "merged"):
                    prior = self.previous(db,c["runId"],"merged" if step=="archive" else "candidate")
                    require(self.allowed(db,"accept" if step=="archive" else "merge",prior["digest"]), "approval")
            if step in ("candidate","merged","archive"):
                def check():
                    with self.tx() as db:
                        self.live(db,c)
                pair = remote.pair(c,prior,check)
                if step == "archive":
                    require(pair == prior["manifest"]["pair"], "late_drift")
                    result = dict(prior, accepted=True, grant=c["grant"])
                else:
                    m = dict(pair=pair, suite=self.cfg["suite"], operation=k, run=c["runId"], phase=step,
                             grant=c["grant"], policy=digest(self.cfg))
                    h = digest(m)
                    with self.tx() as db:
                        self.live(db,c)
                        db.execute("INSERT INTO manifests VALUES(?,?)",(h,encode(m)))
                        audit(db,"manifest",[h,m])
                    report = remote.test(h,check)
                    require(remote.pair(c,prior,check) == pair, "drift")
                    result = dict(manifest=m, report=report, time=int(time.time()), sha=h,
                                  digest=digest([h,report]))
                    if not report["ok"]:
                        status = "TEST_FAILED"
            with self.tx() as db:
                self.live(db,c)
                self.finish(db,k,status,result)
        except Exception as ex:
            with self.tx() as db:
                self.finish(db,k,"FAILED" if isinstance(ex,Denied) else "UNKNOWN",
                            {"reason":str(ex) if isinstance(ex,Denied) else type(ex).__name__})

    def card(self, c):
        role, phase = {"mergeApproval":("merge","candidate"), "accept":("accept","merged")}[c["node"]]
        cfg=self.cfg["cards"]
        require(c["bot"]==cfg["bot"] and c["id"] and type(c["user"]) is int)
        require(not set(cfg["merge"]).intersection(cfg["accept"]))
        who=c["user"]
        binding=encode({k:c[k] for k in ("runId","attempt","round","node","bot","grant","target")})
        now=int(time.time())
        with self.tx() as db:
            grant=db.execute("SELECT expires FROM grants WHERE id=? AND run=? AND revoked=0 AND expires>?",
                             (c["grant"],c["runId"],now)).fetchone()
            require(grant and self.allowed(db,"execute",c["grant"]))
            result=self.previous(db,c["runId"],phase)
            require(result["digest"]==c["target"] and result["manifest"]["policy"]==digest(self.cfg))
            row=db.execute("SELECT binding,expires,signer FROM cards WHERE id=?",(c["id"],)).fetchone()
            if not row:
                require(who==0)
                db.execute("INSERT INTO cards VALUES(?,?,?,NULL)",(c["id"],binding,min(now+900,grant[0])))
                audit(db,"card_issued",[c["id"],binding])
            else:
                require(row[0]==binding and row[1]>now)
                if who:
                    require(who in cfg[role] and who>0)
                    if row[2] is None:
                        db.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?)",
                                   (role,c["target"],"platform/"+str(who),grant[0],1,now))
                        db.execute("UPDATE cards SET signer=? WHERE id=?",(who,c["id"]))
                        audit(db,"card_signed",[c["id"],who,role,c["target"]])
                    else:
                        require(row[2]==who)
        return {"status":"OK"}

    def alert(self, data, claim):
        now=int(time.time())
        with self.tx() as db:
            if claim:
                require(data["project"]==self.cfg["project"])
                db.execute("UPDATE alerts SET status='UNKNOWN' WHERE status='SENDING' AND deadline<=?",(now,))
                row=db.execute("""SELECT a.id,a.run,a.kind FROM alerts a JOIN grants g ON a.run=g.run
                               WHERE a.status='READY' AND g.revoked=0 AND g.expires>? ORDER BY a.rowid LIMIT 1""",(now,)).fetchone()
                if not row:
                    return {}
                lease=uuid.uuid4().hex
                db.execute("UPDATE alerts SET status='SENDING',lease=?,deadline=? WHERE id=?",(lease,now+90,row[0]))
                audit(db,"alert_claim",row)
                return dict(id=row[0],run=row[1],kind=row[2],lease=lease)
            require(data["status"] in ("SENT","BLOCKED","UNKNOWN"))
            row=db.execute("UPDATE alerts SET status=? WHERE id=? AND status='SENDING' AND lease=? AND deadline>?",
                           (data["status"],data["id"],data["lease"],now))
            require(row.rowcount==1)
            audit(db,"alert_result",[data["id"],data["status"]])
            return {"status":"OK"}

    def inspect(self, ref):
        with self.tx() as db:
            g = db.execute("SELECT body,expires,run,revoked FROM grants WHERE id=?",(ref,)).fetchone()
            if g:
                return dict(spec=json.loads(g[0]), expires=g[1], run=g[2], revoked=bool(g[3]), policy=self.cfg)
            r = db.execute("SELECT result FROM jobs WHERE json_extract(result,'$.digest')=?",(ref,)).fetchone()
            require(r)
            return json.loads(r[0])
