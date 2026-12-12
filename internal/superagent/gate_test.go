package superagent

import (
	"agentflow/internal/domain"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func setup(t *testing.T) {
	t.Setenv(Prefix+"PROJECT", "p")
	t.Setenv(Prefix+"WORKFLOW", "w")
	t.Setenv(Prefix+"REPOS", "web,api")
}
func TestDraftBinding(t *testing.T) {
	setup(t)
	for _, s := range []string{`{"repositoryId":"other"}`, `{"repositoryIds":["api","other"]}`, `{"workflowId":"other"}`, `{"repositoryBranches":{"web":"main"}}`, "null"} {
		if _, err := BindDraft([]byte(s)); err == nil {
			t.Fatal(s)
		}
	}
	b, e := BindDraft([]byte(`{"title":"demo"}`))
	if e != nil || !LosesScope(b) || !strings.Contains(string(b), "demo") {
		t.Fatal(string(b), e)
	}
}
func TestRoute(t *testing.T) {
	for _, a := range []struct {
		mode, owner, intent string
		blocked, write      bool
	}{
		{"auto", "", "infer", true, false}, {"auto", "i", "infer", false, false}, {"observe", "i", "infer", true, false},
		{"auto", "i", "create", true, false}, {"auto", "", "create", false, true}, {"auto", "", "attach", true, false},
		{"auto", "i", "attach", false, true}, {"auto", "i", "query", false, false}, {"auto", "", "other", true, false}} {
		r := Decide(a.mode, a.owner, Proposal{a.intent, 1})
		if (r.Answer != "") != a.blocked || !r.ReadOnly != a.write {
			t.Fatal(a, r)
		}
	}
	if !Decide("auto", "", Proposal{"create", 0.1}).ReadOnly {
		t.Fatal("low confidence")
	}
}
func TestFrozenGraph(t *testing.T) {
	setup(t)
	var w domain.WorkflowDefinition
	w.ID = "w"
	w.ProjectID = "p"
	w.Revision = 1
	ids := strings.Fields("scope impact design test implement review candidate mergeApproval merged accept archive")
	for i, id := range ids {
		w.Nodes = append(w.Nodes, domain.WorkflowNode{ID: id, Type: strings.Fields("script agent approval agent agent agent script approval script approval script")[i]})
		if i > 0 {
			w.Edges = append(w.Edges, domain.WorkflowEdge{Source: ids[i-1], Target: id, When: "success"})
		}
	}
	r := []domain.RepositoryContext{{RepositoryID: "web"}, {RepositoryID: "api"}}
	x := domain.TelemetryContext{ProjectID: "p", IssueID: "issue", ResponsibleUserID: 1}
	c, e := Build(w, r, x, "input")
	if e != nil || c.Input == "" {
		t.Fatal(e)
	}
	w.Edges[0].Target = "implement"
	if _, e := Build(w, r, x, "input"); e == nil {
		t.Fatal("skipped approval")
	}
}
func TestReceipt(t *testing.T) {
	for _, status := range []string{"UNKNOWN", "TEST_FAILED", "PASSED"} {
		s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Header.Get("Idempotency-Key") == "" || r.URL.Path != "/v1/steps" {
				t.Error("invalid request")
			}
			json.NewEncoder(w).Encode(Response{Status: status, Ref: "abc"})
		}))
		resp, err := send(context.Background(), s.Client(), s.URL, Command{Step: "candidate", RunID: "run-123", Attempt: 1})
		s.Close()
		if (err == nil) != (status == "PASSED") || resp.Status != status {
			t.Fatal(err)
		}
	}
}
