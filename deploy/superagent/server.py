"""Internal mTLS endpoint. Deploy behind a bounded private ingress."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import pathlib
import re
import ssl
import sqlite3
import time
from delivery import Journal, Denied, audit, digest, encode, require
from remotes import Remotes
from hooks import resolve


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def dispatch(self, role, actor, data):
        j = self.server.journal
        path = self.path
        if self.command=="POST":
            if path=="/v1/decisions":
                return j.decide(actor,role,data)
            if path=="/v1/reconcile":
                require(role=="operator" and data["remoteStopped"] is True and data["ticket"])
                with j.tx() as db:
                    n=db.execute("UPDATE jobs SET status='FAILED' WHERE id=? AND status='UNKNOWN'",
                                 (data["ref"],)).rowcount
                    require(n==1)
                    audit(db,"reconciled",[actor,data])
                return {"status":"FAILED"}
            if path.startswith("/hooks/gitlab/"):
                require(role=="source")
                data=resolve(j,self.server.remote,path.split("/")[-1],self.headers,data)
                path="/v1/events"
            if path=="/v1/events":
                require(role=="source" and data["type"] in ("review","failed","comment"))
                with j.tx() as db:
                    require(db.execute("SELECT 1 FROM grants WHERE run=? AND revoked=0 AND expires>?",
                                       (data["runId"],time.time())).fetchone())
                    row=db.execute("INSERT OR IGNORE INTO inbox VALUES(?,?,?,?,?)",
                                   (data["id"],data["runId"],actor,encode(data),int(time.time())))
                    if row.rowcount:
                        db.execute("INSERT INTO alerts VALUES(?,?,?,'READY',NULL,NULL)",
                                   (digest([actor,data["id"]]),data["runId"],data["type"]))
                        audit(db,"followup",[actor,data["id"],data["runId"]])
                    return {"accepted":bool(row.rowcount)}
            require(role=="engine")
            if path=="/v1/authorize":
                return j.authorize(data)
            if path=="/v1/cards":
                return j.card(data)
            if path in ("/v1/alerts/claim","/v1/alerts/finish"):
                return j.alert(data,path.endswith("claim"))
            require(path=="/v1/steps")
            k=self.headers.get("Idempotency-Key")
            if j.submit(data,k):
                if data["step"] in ("candidate","merged","archive"):
                    self.server.pool.submit(j.perform,data,self.server.remote)
                else:
                    j.perform(data,self.server.remote)
            return j.read(k)
        ref=path.split("/")[-1]
        if path=="/v1/audit":
            require(role=="operator")
            with j.tx() as db:
                rows=db.execute("SELECT * FROM events ORDER BY seq DESC LIMIT 500").fetchall()
                return {"events":rows,"jobs":dict(db.execute("SELECT status,count(*) FROM jobs GROUP BY status"))}
        if path.startswith("/v1/events/"):
            require(role in ("operator","engine"))
            with j.tx() as db:
                return {"items":[json.loads(r[0]) for r in db.execute(
                    "SELECT payload FROM inbox WHERE run=? ORDER BY rowid DESC LIMIT 20",(ref,))]}
        require(re.fullmatch("[a-f0-9]{64}",ref))
        if path.startswith("/v1/steps/"):
            require(role in ("engine","operator"))
            return j.read(ref)
        if path.startswith("/v1/manifests/"):
            require(role=="ci")
            with j.tx() as db:
                row=db.execute("SELECT body FROM manifests WHERE id=?", (ref,)).fetchone()
                require(row)
                return json.loads(row[0])
        require(path.startswith("/v1/inspect/") and role in ("owner","reviewer","customer","operator"))
        return j.inspect(ref)

    def handle_request(self):
        try:
            fingerprint=hashlib.sha256(self.connection.getpeercert(binary_form=True)).hexdigest()
            role, actor=self.server.identities[fingerprint]
            n=int(self.headers.get("Content-Length",0))
            require(0<=n<=65536)
            data=json.loads(self.rfile.read(n)) if n else {}
            result=self.dispatch(role,actor,data)
            code=200
        except (KeyError,ValueError,TypeError,Denied,sqlite3.IntegrityError):
            code,result=403,{"status":"DENIED"}
        except Exception:
            code,result=503,{"status":"UNKNOWN"}
        body=encode(result).encode()
        self.send_response(code)
        self.send_header("Content-Type","application/json")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST=handle_request
    do_GET=handle_request


def run():
    os.umask(0o077)
    root=pathlib.Path(os.environ["DELIVERY_CONFIG"])
    read=lambda name:json.loads((root/name).read_text(encoding="utf-8"))
    cfg=read("policy.json")
    identities=read("identities.json")
    require(len({v[1] for v in identities.values()})==len(identities),"separate_identities")
    require(len({v["projectId"] for v in cfg["repos"].values()})==2)
    require(0<cfg["ttl"]<=86400 and cfg["minTests"]>0)
    require(re.fullmatch("[a-f0-9]{40}",cfg["suite"]))
    require(hashlib.sha256((root/"knowledge.json").read_bytes()).hexdigest()==cfg["knowledge"])
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version=ssl.TLSVersion.TLSv1_2
    tls.verify_mode=ssl.CERT_REQUIRED
    tls.load_cert_chain(root/"server.pem",root/"server.key")
    tls.load_verify_locations(root/"ca.pem")
    with ThreadingHTTPServer((os.getenv("DELIVERY_BIND","127.0.0.1"),8443),Handler) as srv:
        srv.socket=tls.wrap_socket(srv.socket,server_side=True)
        srv.journal=Journal(os.environ["DELIVERY_DB"],cfg)
        srv.remote=Remotes(cfg)
        srv.identities=identities
        with ThreadPoolExecutor(max_workers=4) as srv.pool:
            srv.serve_forever()


if __name__=="__main__":
    run()
