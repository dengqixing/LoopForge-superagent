"""Read-only evidence export from a consistent delivery database snapshot and the platform."""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import urllib.parse
import urllib.request
from pathlib import Path
import zipfile

from delivery import require, encode, digest
from remotes import NoRedirect


def decisions(db, run):
    row=db.execute("SELECT id,body FROM grants WHERE run=?", (run,)).fetchone()
    require(row,"missing grant")
    grant, spec=row
    receipt=db.execute("SELECT result FROM jobs WHERE run=? AND step='archive' ORDER BY rowid DESC LIMIT 1",
                       (run,)).fetchone()
    require(receipt and json.loads(receipt[0]).get("accepted"),"missing receipt")
    rows=[]
    for kind, target in (("execute",grant),("merge",None),("accept",None)):
        if target is None:
            step="candidate" if kind=="merge" else "merged"
            r=db.execute("SELECT status,result FROM jobs WHERE run=? AND step=? ORDER BY rowid DESC LIMIT 1",
                         (run,step)).fetchone()
            require(r and r[0]=="PASSED")
            target=json.loads(r[1])["digest"]
        d=db.execute("SELECT actor,at,expires FROM decisions WHERE kind=? AND target=? AND approved=1",
                     (kind,target)).fetchone()
        require(d,"missing decision")
        rows.append(dict(kind=kind,target=target,actor=d[0],at=d[1],expires=d[2]))
    return json.loads(spec),rows,json.loads(receipt[0])


def lines(items):
    return "".join(encode(x)+"\n" for x in items).encode()


def fetch(path):
    base=os.environ["LOOPFORGE_URL"].rstrip("/")
    require(base.startswith("https://"))
    request=urllib.request.Request(base+"/api/runs/"+path,
                                   headers={"Authorization":os.environ["LOOPFORGE_AUTHORIZATION"]})
    with urllib.request.build_opener(NoRedirect).open(request,timeout=20) as result:
        data=result.read(16_777_217)
        require(len(data)<=16_777_216)
        return data


def bundle(db,run,get=fetch):
    require(re.fullmatch(r"run-\d+",run))
    spec,signatures,receipt=decisions(db,run)
    view=json.loads(get(run))
    require(view["id"]==run and view["status"]=="succeeded" and not view.get("cancelRequested"))
    frozen=view["input"].encode()
    require(hashlib.sha256(frozen).hexdigest()==spec["input"],"input changed")
    files={"requirement.md":frozen,"decisions.jsonl":lines(signatures),
           "receipt.json":encode(receipt).encode(),"spec.json":encode(spec).encode()}
    expected={"scope":"scope.json","impact":"impact.md","test":"acceptance.json",
              "implement":"changes.json","review":"review.md","candidate":"candidate.json",
              "merged":"merged.json","archive":"archive.json"}
    for a in view["artifacts"]:
        node=a["nodeId"]
        if a.get("stale") or expected.get(node)!=a["path"]:
            continue
        require(a["path"] not in files and a["attempt"]==view["nodes"][node]["attempt"])
        raw=get(run+"/artifacts/"+urllib.parse.quote(a["id"],safe="")+"?download=1")
        require(hashlib.sha256(raw).hexdigest()==a["sha256"],"artifact hash mismatch")
        files[a["path"]]=raw
    require(set(expected.values())<=files.keys(),"missing artifact")
    for name,decision in (("candidate",signatures[1]),("merged",signatures[2])):
        require(json.loads(files[name+".json"])["evidence"]["digest"]==decision["target"])
    require(json.loads(files["archive.json"])["evidence"]==receipt)
    for stream, field in (("telemetry","events"),("logs","logs")):
        cursor=0
        items=[]
        while True:
            page=json.loads(get(run+"/"+stream+"?after="+str(cursor)+"&limit=100"))
            require(page["runId"]==run)
            # Never export arbitrary log messages, model prompts or tool parameters.
            items.extend({k:v for k,v in item.items() if k in
                          ("id","seq","sequence","nodeId","category","level","phase","createdAt","attempt")}
                         for item in page[field])
            if not page["hasMore"]:
                break
            require(page["nextAfter"]>cursor,"stalled cursor")
            cursor=page["nextAfter"]
        files["timeline.jsonl" if stream=="telemetry" else "log-index.jsonl"]=lines(items)
    files["manifest.sha256"]="".join(hashlib.sha256(files[k]).hexdigest()+"  "+k+"\n"
                                     for k in sorted(files)).encode()
    return files


def verify(db):
    prev=""
    for _,ts,kind,body,p,h in db.execute("SELECT * FROM events ORDER BY seq"):
        require(prev==p and digest([ts,kind,body,p])==h,"timeline damaged")
        prev=h
    return prev


def main():
    p=argparse.ArgumentParser()
    p.add_argument("run")
    p.add_argument("file")
    args=p.parse_args()
    db=sqlite3.connect(Path(os.environ["DELIVERY_DB"]).resolve().as_uri()+"?mode=ro",uri=True)
    db.execute("BEGIN")
    print("Audit chain tip",verify(db))
    files=bundle(db,args.run)
    db.close()
    os.umask(0o077)
    with zipfile.ZipFile(args.file,"x",zipfile.ZIP_DEFLATED) as z:
        for k,v in files.items():
            z.writestr(k,v)


if __name__=="__main__":
    main()
