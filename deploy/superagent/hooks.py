"""Resolve authenticated GitLab review events against immutable MR ownership."""
import hmac
import os
import json
import re
from delivery import require,digest


def resolve(journal,remote,binding,headers,event):
    policy=journal.cfg["repos"][binding]
    require(re.fullmatch("[A-Za-z0-9_-]+",binding))
    secret=os.environ["GITLAB_HOOK_"+binding.upper()]
    require(len(secret)>=24 and hmac.compare_digest(secret,headers.get("X-Gitlab-Token","")))
    project=policy["projectId"]
    require(event["project"]["id"]==project and event["user"]["id"] not in policy["ignoreUsers"])
    event_id=headers.get("Idempotency-Key") or headers.get("X-Gitlab-Event-UUID")
    require(event_id and len(event_id)<200)
    kind=event["object_kind"]
    require(kind in ("note","merge_request"))
    if kind=="note":
        require(event["object_attributes"]["noteable_type"]=="MergeRequest")
    info=event["object_attributes"] if kind=="merge_request" else event["merge_request"]
    iid=int(info["iid"])
    mr=remote.git(project,"/merge_requests/"+str(iid))
    require(mr["source_project_id"]==mr["target_project_id"]==project and
            mr["iid"]==iid and mr["target_branch"]==policy["base"])
    owners=set()
    with journal.tx() as db:
        for (raw,) in db.execute("""SELECT m.body FROM manifests m JOIN grants g ON
                     g.id=json_extract(m.body,'$.grant') WHERE g.revoked=0 AND g.expires>unixepoch()"""):
            m=json.loads(raw)
            pair=m["pair"].get(binding)
            if pair and pair["project"]==project and pair["iid"]==iid and pair["source"]==mr["sha"]:
                owners.add(m["run"])
    require(len(owners)==1,"ambiguous owner")
    return dict(id=digest([journal.cfg["gitlab"],project,event_id]),runId=owners.pop(),
                type="review",projectId=project,iid=iid,sha=mr["sha"])
