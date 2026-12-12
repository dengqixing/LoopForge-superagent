package superagent

import (
	"agentflow/internal/domain"
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

const Prefix = "LOOPFORGE_SUPERAGENT_"

type Repository struct {
	ID     string `json:"id"`
	Base   string `json:"base"`
	Branch string `json:"branch"`
}

func Knowledge() ([]byte, error) {
	data, err := os.ReadFile(os.Getenv(Prefix + "KNOWLEDGE"))
	var doc struct {
		Version string
		Rules   []struct{ ID, Rule string }
	}
	if err != nil || len(data) > 32768 || json.Unmarshal(data, &doc) != nil || doc.Version == "" || len(doc.Rules) == 0 {
		return nil, errors.New("project knowledge missing or invalid")
	}
	seen := map[string]bool{}
	for _, r := range doc.Rules {
		if r.ID == "" || r.Rule == "" || seen[r.ID] {
			return nil, errors.New("conflicting project rules")
		}
		seen[r.ID] = true
	}
	return data, nil
}

type Command struct {
	Requester  int64        `json:"requester"`
	Knowledge  string       `json:"knowledge"`
	Project    string       `json:"project"`
	Issue      string       `json:"issue"`
	Actor      int64        `json:"actor"`
	Workflow   string       `json:"workflow"`
	Revision   int          `json:"revision"`
	Definition string       `json:"definition"`
	Input      string       `json:"input"`
	RunID      string       `json:"runId"`
	Attempt    int          `json:"attempt"`
	Step       string       `json:"step"`
	Grant      string       `json:"grant"`
	Repos      []Repository `json:"repos"`
}

func SHA(data []byte) string { return fmt.Sprintf("%x", sha256.Sum256(data)) }
func Build(w domain.WorkflowDefinition, rc []domain.RepositoryContext, x domain.TelemetryContext, input string) (Command, error) {
	names := strings.Fields("scope impact design test implement review candidate mergeApproval merged accept archive")
	kinds := strings.Fields("script agent approval agent agent agent script approval script approval script")
	bad := errors.New("protected workflow definition or binding invalid")
	if len(w.Nodes) != len(names) || len(w.Edges) != len(names)-1 || !Protected(w.ProjectID) || w.ProjectID != x.ProjectID || x.IssueID == "" || x.ResponsibleUserID <= 0 || w.Revision < 1 {
		return Command{}, bad
	}
	nodes := map[string]string{}
	for _, n := range w.Nodes {
		nodes[n.ID] = n.Type
	}
	links := map[string]string{}
	for _, e := range w.Edges {
		if e.When != "success" || e.Condition != nil {
			return Command{}, bad
		}
		links[e.Source] = e.Target
	}
	for i, id := range names {
		if nodes[id] != kinds[i] || i > 0 && links[names[i-1]] != id {
			return Command{}, bad
		}
	}
	definition, err := json.Marshal([]any{w.Nodes, w.Edges, w.SandboxProfileID})
	if err != nil {
		return Command{}, err
	}
	c := Command{Requester: x.SuperAgentRequester, Knowledge: x.SuperAgentKnowledge, Project: x.ProjectID, Issue: x.IssueID, Actor: x.ResponsibleUserID, Workflow: w.ID, Revision: w.Revision, Definition: SHA(definition), Input: SHA([]byte(input)), Step: "authorize"}
	ids := []string{}
	for _, r := range rc {
		ids = append(ids, r.RepositoryID)
		c.Repos = append(c.Repos, Repository{r.RepositoryID, r.BaseBranch, r.WorkBranch})
	}
	return c, Check(w.ID, ids)
}

type Response struct {
	Status   string          `json:"status"`
	Grant    string          `json:"grant,omitempty"`
	Ref      string          `json:"ref"`
	Evidence json.RawMessage `json:"evidence,omitempty"`
}

func (c Command) Key() string {
	b, _ := json.Marshal(map[string]any{"runId": c.RunID, "attempt": c.Attempt, "step": c.Step})
	return SHA(b)
}
func client() (*http.Client, string, error) {
	env := func(k string) string { return os.Getenv(Prefix + k) }
	u, err := url.Parse(env("URL"))
	if err != nil || u.Scheme != "https" || u.Host == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return nil, "", errors.New("configure trusted delivery HTTPS endpoint")
	}
	cert, err := tls.LoadX509KeyPair(env("CERT"), env("KEY"))
	if err != nil {
		return nil, "", errors.New("delivery client certificate unavailable")
	}
	roots := x509.NewCertPool()
	ca, err := os.ReadFile(env("CA"))
	if err != nil || !roots.AppendCertsFromPEM(ca) {
		return nil, "", errors.New("delivery CA unavailable")
	}
	tr := &http.Transport{TLSClientConfig: &tls.Config{RootCAs: roots, Certificates: []tls.Certificate{cert}, MinVersion: tls.VersionTLS12}}
	return &http.Client{Timeout: 20 * time.Second, Transport: tr, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}, strings.TrimSuffix(u.String(), "/"), nil
}
func Call(ctx context.Context, c Command) (Response, error) {
	h, base, err := client()
	if err != nil {
		return Response{}, err
	}
	defer h.CloseIdleConnections()
	return send(ctx, h, base, c)
}
func send(ctx context.Context, h *http.Client, base string, c Command) (Response, error) {
	ctx, cancel := context.WithTimeout(ctx, 35*time.Minute)
	defer cancel()
	b, _ := json.Marshal(c)
	path := "/v1/steps"
	if c.Step == "authorize" {
		path = "/v1/authorize"
	}
	method := http.MethodPost
	for {
		var body io.Reader
		if method == http.MethodPost {
			body = bytes.NewReader(b)
		}
		req, err := http.NewRequestWithContext(ctx, method, base+path, body)
		if err != nil {
			return Response{}, err
		}
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Idempotency-Key", c.Key())
		resp, err := h.Do(req)
		if err != nil {
			return Response{}, errors.New("delivery unavailable, reconcile before retry")
		}
		data, err := io.ReadAll(io.LimitReader(resp.Body, 131073))
		resp.Body.Close()
		var r Response
		if err != nil || len(data) > 131072 || resp.StatusCode != 200 || json.Unmarshal(data, &r) != nil || r.Ref == "" || len(r.Ref) > 128 {
			return Response{}, errors.New("invalid delivery receipt")
		}
		if r.Status == "PASSED" && (c.Step != "authorize" || len(r.Grant) == 64) {
			return r, nil
		}
		if r.Status != "PENDING" || c.Step == "authorize" {
			return r, fmt.Errorf("delivery blocked (%s), reference %s", r.Status, r.Ref)
		}
		select {
		case <-ctx.Done():
			return Response{}, ctx.Err()
		case <-time.After(3 * time.Second):
		}
		path = "/v1/steps/" + c.Key()
		method = http.MethodGet
	}
}
