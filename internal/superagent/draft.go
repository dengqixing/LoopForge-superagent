package superagent

import (
	"encoding/json"
	"errors"
	"os"
	"strings"
)

func Repositories() []string {
	ids := strings.Split(os.Getenv("LOOPFORGE_SUPERAGENT_REPOS"), ",")
	for i := range ids {
		ids[i] = strings.TrimSpace(ids[i])
	}
	return ids
}
func BindDraft(raw []byte) ([]byte, error) {
	ids := Repositories()
	wf := os.Getenv("LOOPFORGE_SUPERAGENT_WORKFLOW")
	if err := Check(wf, ids); err != nil {
		return nil, err
	}
	var fields map[string]json.RawMessage
	var d struct {
		RepositoryID, WorkflowID string
		RepositoryIDs            []string
		RepositoryBranches       map[string]string
	}
	bad := errors.New("draft scope conflicts with project")
	if json.Unmarshal(raw, &fields) != nil || fields == nil || json.Unmarshal(raw, &d) != nil || len(d.RepositoryBranches) > 0 || d.WorkflowID != "" && d.WorkflowID != wf {
		return nil, bad
	}
	for _, id := range append(d.RepositoryIDs, d.RepositoryID) {
		if id != "" && id != ids[0] && id != ids[1] {
			return nil, bad
		}
	}
	for k := range fields {
		switch strings.ToLower(k) {
		case "repositoryid", "repositoryids", "workflowid":
			delete(fields, k)
		}
	}
	fields["repositoryId"], _ = json.Marshal(ids[0])
	fields["repositoryIds"], _ = json.Marshal(ids)
	fields["workflowId"], _ = json.Marshal(wf)
	return json.Marshal(fields)
}

type Route struct {
	ReadOnly                      bool
	Answer, Prompt, Intent, Owner string
}
type Proposal struct {
	Intent     string
	Confidence float64
}

func Decide(mode, owner string, p Proposal) Route {
	r := Route{ReadOnly: true, Intent: p.Intent, Owner: owner}
	if owner != "" {
		r.Prompt = "\n当前话题只对应 Issue " + owner + "。请引用该需求，禁止重复提单。"
	}
	if p.Confidence < 0.85 || p.Confidence > 1 {
		r.Answer = "请明确是新建需求、查询进度还是补充当前任务。"
		return r
	}
	switch p.Intent {
	case "query", "diagnose":
		r.Prompt += "\n只读查询。"
	case "create":
		if owner != "" {
			r.Answer = "本话题已有任务。请另开话题提交新需求。"
		} else {
			r.ReadOnly = false
			r.Prompt += "\n只生成一份新需求草稿，交给发起人确认。"
		}
	case "attach":
		if owner == "" {
			r.Answer = "未找到话题任务，请引用原任务卡片。"
		} else {
			r.ReadOnly = false
			r.Prompt += "\n只生成该需求的补充评论草稿。"
		}
	case "infer":
		if mode != "auto" || owner == "" {
			r.Answer = "没有执行推断任务。请明确需要查询的内容。"
		} else {
			r.Prompt += "\n仅汇总当前任务测试失败原因。"
		}
	case "stop":
		r.Answer = "请在运行详情中使用停止操作，取消前请核对任务编号。"
	default:
		r.Answer = "请明确要查询、补充或新建的需求。"
	}
	return r
}
