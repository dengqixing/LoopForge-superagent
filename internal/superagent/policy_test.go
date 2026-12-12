package superagent

import "testing"

func TestAdmission(t *testing.T) {
	t.Setenv("LOOPFORGE_SUPERAGENT_PROJECT", "p")
	t.Setenv("LOOPFORGE_SUPERAGENT_WORKFLOW", "w")
	t.Setenv("LOOPFORGE_SUPERAGENT_REPOS", "web,api")
	if Check("w", []string{"api", "web"}) != nil || Check("bad", []string{"api", "web"}) == nil {
		t.Fatal("workflow guard")
	}
	for _, ids := range [][]string{{"api"}, {"api", "api"}, {"api", "other"}, {"api", "web", "extra"}} {
		if Check("w", ids) == nil {
			t.Fatal(ids)
		}
	}
	if Scope("t", "b", "p", "g", "1") == Scope("t", "b", "p", "g", "2") {
		t.Fatal("threads collided")
	}
	if !LosesScope([]byte(`{"repositoryIds":["api","web"]}`)) || LosesScope([]byte(`{"repositoryIds":["api"]}`)) {
		t.Fatal("repository protection")
	}
}
