// Package superagent contains a deliberately narrow opt-in policy for ONE pilot.
package superagent

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"os"
	"strings"
)

func Protected(project string) bool {
	return project != "" && project == os.Getenv("LOOPFORGE_SUPERAGENT_PROJECT")
}

func Reserved(workflow string) bool {
	return os.Getenv("LOOPFORGE_SUPERAGENT_PROJECT") != "" && workflow != "" && workflow == os.Getenv("LOOPFORGE_SUPERAGENT_WORKFLOW")
}

func Topics(project string) bool {
	return Protected(project) && os.Getenv("LOOPFORGE_SUPERAGENT_TOPICS") == "1"
}

func Scope(tenant, bot, project, chat, root string) string {
	b, _ := json.Marshal([]string{"feishu-v1", tenant, bot, project, chat, root})
	h := sha256.Sum256(b)
	return hex.EncodeToString(h[:])
}

func LosesScope(body []byte) bool {
	var d struct {
		RepositoryIDs      []string
		RepositoryBranches map[string]string
	}
	if json.Unmarshal(body, &d) != nil {
		return true
	}
	return len(d.RepositoryIDs) > 1 || len(d.RepositoryBranches) > 0
}

func Check(wf string, actual []string) error {
	bad := errors.New("pilot workflow or exact repository set mismatch")
	if !Reserved(wf) {
		return bad
	}
	want := map[string]bool{}
	for _, s := range strings.Split(os.Getenv("LOOPFORGE_SUPERAGENT_REPOS"), ",") {
		id := strings.TrimSpace(s)
		if id == "" || want[id] {
			return bad
		}
		want[id] = true
	}
	if len(want) != 2 || len(actual) != 2 {
		return bad
	}
	for _, id := range actual {
		if !want[id] {
			return bad
		}
		delete(want, id)
	}
	return nil
}
