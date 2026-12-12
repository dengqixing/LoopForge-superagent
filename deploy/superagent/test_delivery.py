import json
from unittest.mock import patch
from evidence import verify,bundle
from hooks import resolve
import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from delivery import Journal, Denied, digest, key
from remotes import Remotes
from server import Handler
from types import SimpleNamespace

ROOT=Path(__file__).parent


class Fixture(Remotes):
    merged=False
    drift=False
    fail=False
    wrong=False
    changed=False
    def git(self,pid,path,form=None):
        source="b"*40
        base="a"*40
        merged="c"*40
        if path.startswith("/repository/branches/"):
            if "feature" in path:
                return {"commit":{"id":source}}
            return {"commit":{"id":merged if self.merged else base}}
        if path.startswith("/repository/commits/"):
            return {"parent_ids":[base,source]}
        if path.startswith("/merge_requests?"):
            return []
        if path=="/merge_requests":
            return {"iid":1}
        if path.endswith("approvals"):
            return {"approved":True,"approved_by":[{"user":{"id":pid+200}}]}
        if "diffs?" in path:
            return [{"old_path":"src/a","new_path":"src/tests/x" if self.changed else "src/b"}]
        return dict(iid=1,source_project_id=pid,target_project_id=pid,source_branch="feature/demo",
                    target_branch="main",state="merged" if self.merged else "opened",
                    sha="d"*40 if self.drift else source,diff_refs={"base_sha":base},
                    changes_count="1",has_conflicts=False,merge_commit_sha=merged)

    def jenkins(self,path,form=None):
        if form:
            self.manifest=form["MANIFEST_SHA256"]
            return None,{"Location":"https://ci.example.org/queue/item/9/"}
        if path.startswith("/queue/"):
            return {"executable":{"number":12}},{}
        if "artifact" in path:
            return dict(build=12, manifest=self.manifest, suite=self.cfg["suite"],
                        environment=self.cfg["environment"],artifact="f"*64),{}
        if "testReport" in path:
            return dict(failCount=int(self.fail),skipCount=0,totalCount=2),{}
        return dict(number=12,queueId=9,building=False,result="UNSTABLE" if self.fail else "SUCCESS",
                      actions=[{"parameters":[dict(name="MANIFEST_SHA256",value="bad" if self.wrong else self.manifest)]}]),{}


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.cfg=json.loads((ROOT/"policy.example.json").read_text())
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.j=Journal(Path(self.tmp.name)/"state.db",self.cfg)
        self.remote=Fixture(self.cfg)
        self.c=dict(project="sample",issue="i1",workflow=self.cfg["workflow"],actor=3,requester=9,revision=2,
                    definition="f"*64,input="d"*64,knowledge=self.cfg["knowledge"],runId="run-1",attempt=1,step="scope",
                    repos=[dict(id=r,base="main",branch="feature/demo") for r in ("web","api")])
        grant=self.j.authorize(self.c)["ref"]
        self.assertEqual(self.j.authorize(self.c)["status"],"APPROVAL_REQUIRED")
        self.decide("owner","execute",grant)
        self.c["grant"]=self.j.authorize(self.c)["grant"]

    def decide(self,role,kind,h):
        return self.j.decide(role,role,dict(target=h,kind=kind,approve=True))

    def step(self,step,status="PASSED",attempt=1):
        c=dict(self.c,step=step,attempt=attempt)
        k=key(c)
        self.assertTrue(self.j.submit(c,k))
        self.j.perform(c,self.remote)
        row=self.j.read(k)
        self.assertEqual(row["status"],status,row)
        return row["evidence"]

    def test_all_nodes_and_audit(self):
        nodes=json.loads((ROOT/"workflow.json").read_text())["nodes"]
        self.assertEqual(len(nodes),11)
        for node in nodes:
            step=node["id"]
            data=self.step(step)
            if step=="candidate":
                self.decide("reviewer","merge",data["digest"])
                self.remote.merged=True
            if step=="merged":
                self.decide("customer","accept",data["digest"])
            if step=="archive":
                self.assertTrue(data["accepted"])
        prev=""
        with self.j.tx() as db:
            for _,ts,kind,body,p,h in db.execute("SELECT * FROM events ORDER BY seq"):
                self.assertEqual(prev,p)
                self.assertEqual(h,digest([ts,kind,body,p]))
                prev=h

    def test_race(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sum(pool.map(lambda _:self.j.submit(self.c,key(self.c)),range(12))),1)

    def test_replay(self):
        self.step("scope")
        self.assertFalse(self.j.submit(self.c,key(self.c)))
        for edit in ({"runId":"run-2"},{"project":"p"},{"input":"a"*64},{"actor":9},{"knowledge":"b"*64}):
            cmd=dict(self.c,**edit)
            with self.assertRaises(Denied):
                self.j.submit(cmd,key(cmd))

    def test_revoked(self):
        self.step("scope")
        self.decide("owner","revoke",self.c["grant"])
        with self.assertRaises(Denied):
            self.step("impact")

    def test_paths(self):
        self.step("scope")
        self.remote.changed=True
        self.step("candidate","FAILED")

    def test_failed_suite(self):
        self.step("scope")
        self.remote.fail=True
        self.step("candidate","TEST_FAILED")
        self.step("merged","FAILED")

    def test_drift(self):
        self.step("scope")
        h=self.step("candidate")["digest"]
        self.decide("reviewer","merge",h)
        self.remote.drift=self.remote.merged=True
        self.step("merged","FAILED")

    def test_wrong_build(self):
        self.step("scope")
        self.remote.wrong=True
        self.step("candidate","FAILED")

    def test_recovery(self):
        self.j.submit(self.c,key(self.c))
        j=Journal(self.j.path,self.cfg)
        self.assertEqual(j.read(key(self.c))["status"],"UNKNOWN")

    def test_permissions(self):
        self.step("scope")
        h=self.step("candidate")["digest"]
        with self.assertRaises(Denied):
            self.decide("owner","merge",h)
        with self.assertRaises(Denied):
            self.decide("customer","accept",h)
        self.step("merged","FAILED")

    def test_subscription(self):
        self.step("scope")
        api=SimpleNamespace(server=SimpleNamespace(journal=self.j),command="POST",path="/v1/events")
        data=dict(id="e1",type="review",runId="run-1")
        for accepted in (True,False):
            self.assertEqual(Handler.dispatch(api,"source","a",data)["accepted"],accepted)
        with self.assertRaises(Denied):
            Handler.dispatch(api,"source","a",dict(data,runId="run-2"))

        alert=self.j.alert({"project":"sample"},True)
        self.assertEqual(alert["run"],"run-1")
        self.assertEqual(self.j.alert({"project":"sample"},True),{})
        with self.assertRaises(Denied):
            self.j.alert(dict(alert,lease="bad",status="SENT"),False)
        self.j.alert(dict(alert,status="SENT"),False)

    def test_card_receipts(self):
        self.step("scope")
        digest1=self.step("candidate")["digest"]
        c=dict(user=0,bot="sample-bot",id="d1",node="mergeApproval",attempt=1,round=0,
               runId="run-1",target=digest1,grant=self.c["grant"])
        self.j.card(c)
        for edit in (dict(user=1003),dict(user=1001,attempt=2),dict(user=1001,target="x"),
                     dict(user=1001,bot="other"),dict(user=1001,id="never-issued")):
            with self.assertRaises(Denied):
                self.j.card(dict(c,**edit))
        self.j.card(dict(c,user=1001))
        self.j.card(dict(c,user=1001))
        with self.assertRaises(Denied):
            self.j.card(dict(c,user=1002))
        self.remote.merged=True
        digest2=self.step("merged")["digest"]
        c.update(id="d2",node="accept",target=digest2)
        self.j.card(c)
        self.j.card(dict(c,user=1003))
        self.assertTrue(self.step("archive")["accepted"])

    @patch.dict("os.environ",{"GITLAB_HOOK_API":"a"*32})
    def test_hook(self):
        self.step("scope")
        self.step("candidate")
        event=dict(object_kind="note",object_attributes={"noteable_type":"MergeRequest"},
                   merge_request={"iid":1},project={"id":101},user={"id":88})
        headers={"X-Gitlab-Token":"a"*32,"Idempotency-Key":"event1"}
        self.assertEqual(resolve(self.j,self.remote,"api",headers,event)["runId"],"run-1")
        for change in (dict(user={"id":901}),dict(project={"id":102})):
            with self.assertRaises(Denied):
                resolve(self.j,self.remote,"api",headers,dict(event,**change))
        with self.assertRaises(Denied):
            resolve(self.j,self.remote,"api",{},event)

    def test_export(self):
        self.c["input"]=hashlib.sha256(b"example").hexdigest()
        g=self.j.authorize(self.c)["ref"]
        self.decide("owner","execute",g)
        self.c["grant"]=g
        run=self.c["runId"]
        view=dict(id=run,input="example",status="succeeded",nodes={},artifacts=[])
        content={}
        for n in json.loads((ROOT/"workflow.json").read_text())["nodes"]:
            node=n["id"]
            data=self.step(node)
            if node=="candidate":
                self.decide("reviewer","merge",data["digest"])
                self.remote.merged=True
            if node=="merged":
                self.decide("customer","accept",data["digest"])
            for output in n.get("artifactOutputs",[]):
                raw=json.dumps({"evidence":data}).encode()
                view["nodes"][node]={"attempt":1}
                view["artifacts"].append(dict(nodeId=node,id=node,path=output["path"],attempt=1,
                                             sha256=hashlib.sha256(raw).hexdigest()))
                content[run+"/artifacts/"+node+"?download=1"]=raw
        content[run]=json.dumps(view).encode()
        for stream in ("logs","telemetry"):
            content[run+"/"+stream+"?after=0&limit=100"]=json.dumps(dict(runId=run,logs=[],events=[],hasMore=False)).encode()
        with self.j.tx() as db:
            self.assertEqual(len(verify(db)),64)
            self.assertIn("manifest.sha256",bundle(db,run,content.__getitem__))
            content[run+"/artifacts/impact?download=1"]=b"changed"
            with self.assertRaises(Denied):
                bundle(db,run,content.__getitem__)
