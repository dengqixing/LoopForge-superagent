package superagent

import (
	"agentflow/internal/domain"
	"bytes"
	"context"
	"encoding/json"
	"os"
	"testing"
)

// A disposable local service only. The smoke fixture never targets a deployed instance.
func TestLocalMTLS(t *testing.T) {
	root := os.Getenv("LF_TEST_MTLS")
	if root == "" {
		t.Skip("set by deploy/superagent/smoke.py")
	}
	setup(t)
	t.Setenv(Prefix+"KNOWLEDGE", root+"/knowledge.json")
	t.Setenv(Prefix+"URL", "https://127.0.0.1:18443")
	t.Setenv(Prefix+"CA", root+"/ca.pem")
	identity := func(user string) {
		t.Setenv(Prefix+"CERT", root+"/"+user+".pem")
		t.Setenv(Prefix+"KEY", root+"/"+user+".key")
	}
	identity("engine")
	raw, err := os.ReadFile(root + "/workflow.json")
	if err != nil {
		t.Fatal(err)
	}
	var w domain.WorkflowDefinition
	if err = json.Unmarshal(raw, &w); err != nil {
		t.Fatal(err)
	}
	for _, check := range []func(domain.WorkflowDefinition) error{domain.ValidateWorkflowDAG, domain.ValidateWorkflowRejectTargets, domain.ValidateWorkflowApprovers, domain.ValidateWorkflowKnowledge, domain.ValidateWorkflowPreparation, domain.ValidateWorkflowRunnerBindings} {
		if err := check(w); err != nil {
			t.Fatal(err)
		}
	}
	w.Revision = 1
	t.Setenv(Prefix+"PROJECT", w.ProjectID)
	t.Setenv(Prefix+"WORKFLOW", w.ID)
	data, err := Knowledge()
	if err != nil {
		t.Fatal(err)
	}
	c, err := Build(w, []domain.RepositoryContext{{RepositoryID: "api", BaseBranch: "main"}, {RepositoryID: "web", BaseBranch: "main"}},
		domain.TelemetryContext{ProjectID: w.ProjectID, IssueID: "i", ResponsibleUserID: 9, SuperAgentRequester: 10, SuperAgentKnowledge: SHA(data)}, "scope")
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	r, err := Call(ctx, c)
	if err == nil || r.Status != "APPROVAL_REQUIRED" {
		t.Fatal(err, r)
	}
	approve := func() int {
		h, base, e := client()
		if e != nil {
			t.Fatal(e)
		}
		defer h.CloseIdleConnections()
		b, _ := json.Marshal(map[string]any{"kind": "execute", "approve": true, "target": r.Ref})
		resp, e := h.Post(base+"/v1/decisions", "application/json", bytes.NewReader(b))
		if e != nil {
			t.Fatal(e)
		}
		defer resp.Body.Close()
		return resp.StatusCode
	}
	if approve() != 403 {
		t.Fatal("engine self approval")
	}
	identity("owner")
	if approve() != 200 {
		t.Fatal("owner")
	}
	identity("engine")
	r, err = Call(ctx, c)
	if err != nil {
		t.Fatal(err)
	}
	c.RunID = "run-123"
	c.Attempt = 1
	c.Step = "scope"
	c.Grant = r.Grant
	for i := 0; i < 2; i++ {
		receipt, err := Call(ctx, c)
		if err != nil || receipt.Status != "PASSED" || receipt.Ref != c.Key() {
			t.Fatal(receipt, err)
		}
	}
	identity("source")
	var accepted struct{ Accepted bool }
	if err = action(ctx, "events", map[string]string{"runId": c.RunID, "id": "source-1", "type": "review"}, &accepted); err != nil || !accepted.Accepted {
		t.Fatal(err)
	}
	identity("engine")
	alert, err := Claim(ctx)
	if err != nil || alert.Run != c.RunID || alert.Kind != "review" || alert.Finish(ctx, "SENT") != nil {
		t.Fatal(alert, err)
	}
	for i := range c.Repos {
		c.Repos[i].Branch = "feature/demo"
	}
	c.Step = "candidate"
	receipt, err := Call(ctx, c)
	if err != nil {
		t.Fatal(receipt, err)
	}
	b, _ := json.Marshal(receipt)
	run := domain.Run{ID: c.RunID, ExecutionContext: domain.TelemetryContext{ProjectID: c.Project, SuperAgentGrant: c.Grant}, Nodes: map[string]*domain.NodeRun{"candidate": {Status: "succeeded", Output: string(b)}}}
	d := domain.NotificationDelivery{ID: "d", BotID: "sample-bot", RunID: c.RunID, NodeID: "mergeApproval", EventType: "waiting", Attempt: 1}
	t.Setenv(Prefix+"CARDS", "1")
	if !CardEnabled(run, d) {
		t.Fatal("missing card")
	}
	if _, err := Card(ctx, run, d, 0); err != nil {
		t.Fatal(err)
	}
	if _, err := Card(ctx, run, d, 1003); err == nil {
		t.Fatal("acceptor signed a technical review")
	}
	if _, err := Card(ctx, run, d, 1001); err != nil {
		t.Fatal(err)
	}
	c.Step = "scope"
	c.Input = SHA([]byte("changed"))
	if _, err = Call(ctx, c); err == nil {
		t.Fatal("changed spec")
	}
}
