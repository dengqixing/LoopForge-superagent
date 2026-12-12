"""GitLab merge-commit policy and a fixed trusted Jenkins job."""
import base64
import json
import os
import re
import time
import urllib.parse as url
import urllib.request as http
from delivery import require


class NoRedirect(http.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def request(endpoint, headers, form=None):
    require(endpoint.startswith("https://"))
    data = url.urlencode(form).encode() if form is not None else None
    req = http.Request(endpoint, data=data, headers=headers)
    with http.build_opener(NoRedirect).open(req, timeout=15) as resp:
        raw = resp.read(4_194_305)
        require(len(raw)<=4_194_304, "oversize")
        return (json.loads(raw) if raw else None, resp.headers)


def sha(s):
    require(isinstance(s,str) and re.fullmatch("[0-9a-f]{40}",s), "sha")
    return s


class Remotes:
    def __init__(self, cfg):
        self.cfg = cfg

    def git(self, project, path, form=None):
        body, headers = request(self.cfg["gitlab"]+"/api/v4/projects/"+str(project)+path,
                                {"PRIVATE-TOKEN":os.environ["GITLAB_TOKEN"]},form)
        require(not headers.get("X-Next-Page"), "pagination")
        return body

    def pair(self, c, prior, check):
        pair = {}
        for item in c["repos"]:
            check()
            rid, source, target = item["id"], item["branch"], item["base"]
            policy = self.cfg["repos"][rid]
            pid = policy["projectId"]
            require(source and source!=target and re.fullmatch(policy["workPattern"],source), "branch")
            require(target==policy["base"])
            git = lambda path, form=None:self.git(pid,path,form)
            branch = lambda ref:sha(git("/repository/branches/"+url.quote(ref,safe=""))["commit"]["id"])
            base = branch(target)
            if not prior:
                args = dict(source_branch=source,target_branch=target)
                found = git("/merge_requests?state=opened&"+url.urlencode(args))
                require(len(found)<=1, "multiple_mrs")
                if not found:
                    check()
                    found = [git("/merge_requests",dict(args,title="Delivery "+c["runId"]))]
                iid = int(found[0]["iid"])
            else:
                old = prior["manifest"]["pair"][rid]
                iid = old["iid"]
            path = "/merge_requests/"+str(iid)
            mr = git(path)
            require(mr["iid"]==iid and mr["source_project_id"]==mr["target_project_id"]==pid
                    and mr["target_branch"]==target and mr["source_branch"]==source,"mr_binding")
            head = sha(mr["sha"])
            approval = git(path+"/approvals")
            require(approval["approved"] is True and any(a["user"]["id"] in policy["reviewers"]
                    for a in approval["approved_by"]), "review")
            if not prior:
                require(mr["state"]=="opened" and not mr.get("draft") and not mr["has_conflicts"]
                        and branch(source)==head and mr["diff_refs"]["base_sha"]==base, "rebase_required")
                changes = git(path+"/diffs?per_page=100")
                require(0 < len(changes) <= policy["maxFiles"] and int(mr["changes_count"])==len(changes),"diff_budget")
                for change in changes:
                    require(not change.get("collapsed") and not change.get("too_large"),"incomplete_diff")
                    for name in (change["old_path"],change["new_path"]):
                        require(".." not in name.split("/") and any(name.startswith(x) for x in policy["allow"])
                                and not re.search(policy["forbid"],name),"path")
                verified = head
            else:
                require(mr["state"]=="merged" and head==old["source"] and base==sha(mr["merge_commit_sha"])
                        and not mr.get("squash_commit_sha"),"merge_drift")
                require(git("/repository/commits/"+base)["parent_ids"]==[old["before"],head],"merge_parents")
                verified, base = base, old["before"]
            pair[rid] = dict(iid=iid, project=pid, source=head, before=base, verified=verified, target=target)
        return pair

    def jenkins(self,path,form=None):
        auth = base64.b64encode(os.environ["JENKINS_USER_TOKEN"].encode()).decode()
        return request(self.cfg["jenkins"]+path,{"Authorization":"Basic "+auth},form)

    def test(self,h,check):
        job = "/job/"+url.quote(self.cfg["job"],safe="")+"/"
        check()
        _,headers = self.jenkins(job+"buildWithParameters",{"MANIFEST_SHA256":h})
        location = headers["Location"]
        queue = re.search(r"/queue/item/(\d+)/?$",location)
        require(queue, "queue_location")
        until = time.monotonic()+1800
        number = None
        while time.monotonic()<until:
            check()
            if number is None:
                q,_ = self.jenkins("/queue/item/"+queue[1]+"/api/json")
                require(not q.get("cancelled"), "cancelled")
                if q.get("executable"):
                    number = int(q["executable"]["number"])
            if number is not None:
                prefix = job+str(number)+"/"
                build,_ = self.jenkins(prefix+"api/json")
                if not build["building"] and build["result"]:
                    require(build["number"]==number and build["queueId"]==int(queue[1]),"queue_identity")
                    values=[p["value"] for a in build["actions"] for p in a.get("parameters",[])
                            if p["name"]=="MANIFEST_SHA256"]
                    require(values==[h] and build["result"] in ("SUCCESS","UNSTABLE","FAILURE"), "build_identity")
                    att,_ = self.jenkins(prefix+"artifact/receipt.json")
                    tests,_ = self.jenkins(prefix+"testReport/api/json")
                    require(att["manifest"]==h and att["suite"]==self.cfg["suite"] and
                            att["environment"]==self.cfg["environment"] and att["build"]==number
                            and re.fullmatch("[0-9a-f]{64}",att["artifact"]) and
                            tests["totalCount"]>=self.cfg["minTests"] and tests["skipCount"]==0,"test_evidence")
                    require(tests["failCount"]>0 or build["result"]=="SUCCESS","infrastructure")
                    return dict(ok=tests["failCount"]==0,failed=tests["failCount"],count=tests["totalCount"],
                                build=number,queue=int(queue[1]),receipt=att)
            time.sleep(4)
        raise TimeoutError()
