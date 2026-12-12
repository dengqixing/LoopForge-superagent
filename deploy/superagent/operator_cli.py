"""Read or sign a single immutable decision using an operator mTLS identity."""
import argparse
import json
import os
import re
import ssl
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def main():
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["inspect","execute","merge","accept","revoke","audit","events","step"])
    p.add_argument("ref",nargs="?")
    p.add_argument("--approve",action="store_true")
    p.add_argument("--reject",action="store_true")
    args=p.parse_args()
    base=os.environ["DELIVERY_URL"].rstrip("/")
    if not base.startswith("https://"):
        p.error("HTTPS required")
    tls=ssl.create_default_context(cafile=os.environ["DELIVERY_CA"])
    tls.load_cert_chain(os.environ["DELIVERY_CERT"],os.environ["DELIVERY_KEY"])
    client=urllib.request.build_opener(NoRedirect,urllib.request.HTTPSHandler(context=tls))
    if args.action!="audit" and not re.fullmatch("run-[0-9]+" if args.action=="events" else "[0-9a-f]{64}",args.ref or ""):
        p.error("invalid reference")
    data=None
    if args.action in ("execute","merge","accept","revoke"):
        if args.approve==args.reject or (args.action=="revoke" and args.approve):
            p.error("choose --approve or --reject, revoke requires --reject")
        data=json.dumps(dict(kind=args.action,target=args.ref,approve=args.approve)).encode()
        path="decisions"
    else:
        path={"step":"steps"}.get(args.action,args.action)
        if args.ref:
            path+="/"+args.ref
    req=urllib.request.Request(base+"/v1/"+path,data,{"Content-Type":"application/json"})
    with client.open(req,timeout=15) as res:
        print(json.dumps(json.load(res),ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
