"""Trusted Jenkins agent helper. Install read-only outside the workspace."""
from pathlib import Path
import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import urllib.request


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def require(ok):
    if not ok:
        raise ValueError("Untrusted build input")


def checkout(name, repo, sha):
    require(re.fullmatch("[a-f0-9]{40}",sha) and repo.startswith("https://"))
    run("git","init","--quiet",name)
    run("git","-C",name,"fetch","--no-tags","--depth=1",repo,sha)
    run("git","-C",name,"checkout","--detach","FETCH_HEAD")
    require(run("git","-C",name,"rev-parse","HEAD")==sha)


def main(action):
    root=Path("/opt/delivery")
    h=os.environ["MANIFEST_SHA256"]
    require(re.fullmatch("[0-9a-f]{64}",h))
    cfg=json.loads((root/"ci.json").read_text())
    compose=["docker","compose","--project-directory",str(Path.cwd()),"-p","test-"+h[:16],
             "-f",str(root/"compose.yaml")]
    if action=="fetch":
        ctx=ssl.create_default_context(cafile=str(root/"ca.pem"))
        ctx.load_cert_chain(root/"ci.pem",root/"ci.key")
        require(cfg["gateway"].startswith("https://"))
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args):
                return None
        opener=urllib.request.build_opener(NoRedirect,urllib.request.HTTPSHandler(context=ctx))
        with opener.open(cfg["gateway"]+"/v1/manifests/"+h,timeout=10) as stream:
            raw=stream.read()
        require(hashlib.sha256(raw).hexdigest()==h)
        manifest=json.loads(raw)
        require(set(manifest["pair"])=={"api","web"})
        for name,r in manifest["pair"].items():
            require(r["project"]==cfg[name]["id"])
            checkout(name,cfg[name]["url"],r["verified"])
        checkout("suite",cfg["suite"],manifest["suite"])
    elif action=="deploy":
        run(*compose,"build","--no-cache")
        run(*compose,"up","--no-build","--wait","--wait-timeout","240")
        ids=sorted(run(*compose,"images","-q").splitlines())
        require(len(ids)>=2)
        receipt=dict(manifest=h,environment="isolated-test",build=int(os.environ["BUILD_NUMBER"]),
                     artifact=hashlib.sha256("\n".join(ids).encode()).hexdigest(),
                     suite=run("git","-C","suite","rev-parse","HEAD"))
        Path("receipt.json").write_text(json.dumps(receipt))
    elif action=="cleanup":
        run(*compose,"down","--volumes","--remove-orphans")
    else:
        raise ValueError("Unknown action")


if __name__=="__main__":
    main(sys.argv[1])
