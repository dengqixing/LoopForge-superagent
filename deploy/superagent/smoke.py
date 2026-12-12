"""Generate disposable identities, run the real Go client against a loopback HTTPS server."""
import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import ssl
from http.server import ThreadingHTTPServer
from ipaddress import ip_address

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from server import Handler
from delivery import Journal
from test_delivery import Fixture
from concurrent.futures import ThreadPoolExecutor


def generate(root,name,issuer=None):
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    subject=x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,name)])
    now=datetime.datetime.now(datetime.timezone.utc)
    template=(x509.CertificateBuilder().subject_name(subject)
              .issuer_name(issuer[0].subject if issuer else subject)
              .public_key(key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(now-datetime.timedelta(minutes=2))
              .not_valid_after(now+datetime.timedelta(minutes=20))
              .add_extension(x509.BasicConstraints(ca=issuer is None,path_length=None),critical=True))
    if name=="server":
        template=template.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]),False)
    cert=template.sign(issuer[1] if issuer else key,hashes.SHA256())
    (root/(name+".pem")).write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (root/(name+".key")).write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                      serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    return cert,key


def smoke():
    here=Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        for f in ["workflow.json","knowledge.json"]:
            shutil.copyfile(here/f,root/f)
        ca=generate(root,"ca")
        generate(root,"server",ca)
        ids={generate(root,n,ca)[0].fingerprint(hashes.SHA256()).hex():[n,n] for n in ("engine","owner","source")}
        cfg=json.loads((here/"policy.example.json").read_text(encoding="utf8"))
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(root/"server.pem",root/"server.key")
        tls.load_verify_locations(root/"ca.pem")
        tls.verify_mode=ssl.CERT_REQUIRED
        with ThreadingHTTPServer(("127.0.0.1",18443),Handler) as srv:
            srv.socket=tls.wrap_socket(srv.socket,server_side=True)
            srv.identities=ids
            srv.journal=Journal(root/"test.db",cfg)
            srv.remote=Fixture(cfg)
            srv.pool=ThreadPoolExecutor(max_workers=1)
            threading.Thread(target=srv.serve_forever,daemon=True).start()
            try:
                subprocess.run(["go","test","-count=1","-v","-cover","./internal/superagent"],
                               cwd=here.parents[1],env=dict(os.environ,LF_TEST_MTLS=tmp),check=True,timeout=150)
            finally:
                srv.shutdown()
                srv.pool.shutdown()


if __name__=="__main__":
    smoke()
