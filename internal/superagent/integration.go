package superagent

import (
	"agentflow/internal/domain"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"time"
)

func action(ctx context.Context, path string, data any, result any) error {
	h, base, err := client()
	if err != nil {
		return err
	}
	defer h.CloseIdleConnections()
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	body, err := json.Marshal(data)
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, "POST", base+"/v1/"+path, bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := h.Do(req)
	if err != nil {
		return errors.New("delivery service unavailable")
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 || json.NewDecoder(io.LimitReader(resp.Body, 65536)).Decode(result) != nil {
		return errors.New("delivery rejected")
	}
	return nil
}
func CardEnabled(run domain.Run, delivery domain.NotificationDelivery) bool {
	return os.Getenv(Prefix+"CARDS") == "1" && Protected(run.ExecutionContext.ProjectID) && run.ExecutionContext.SuperAgentGrant != "" && delivery.EventType == "waiting" && (delivery.NodeID == "mergeApproval" || delivery.NodeID == "accept")
}

// Bind the immutable receipt from the exact completed node, not a model-provided digest.
func Card(ctx context.Context, run domain.Run, d domain.NotificationDelivery, user int64) (string, error) {
	phase := "candidate"
	if d.NodeID == "accept" {
		phase = "merged"
	}
	n := run.Nodes[phase]
	var receipt struct {
		Evidence struct {
			Digest string `json:"digest"`
		} `json:"evidence"`
	}
	if n == nil || n.Status != "succeeded" || json.Unmarshal([]byte(n.Output), &receipt) != nil || len(receipt.Evidence.Digest) != 64 {
		return "", errors.New("no evidence")
	}
	var reply struct{ Status string }
	err := action(ctx, "cards", map[string]any{"id": d.ID, "runId": run.ID, "attempt": d.Attempt, "round": d.ReworkCount, "node": d.NodeID, "bot": d.BotID, "grant": run.ExecutionContext.SuperAgentGrant, "target": receipt.Evidence.Digest, "user": user}, &reply)
	if err != nil || reply.Status != "OK" {
		return "", errors.New("receipt or permission invalid")
	}
	return receipt.Evidence.Digest, nil
}

type Alert struct {
	ID    string `json:"id"`
	Run   string `json:"run"`
	Kind  string `json:"kind"`
	Lease string `json:"lease"`
}

func Claim(ctx context.Context) (Alert, error) {
	var a Alert
	err := action(ctx, "alerts/claim", map[string]string{"project": os.Getenv(Prefix + "PROJECT")}, &a)
	return a, err
}
func (a Alert) Finish(ctx context.Context, status string) error {
	var reply struct{ Status string }
	return action(ctx, "alerts/finish", map[string]string{"id": a.ID, "lease": a.Lease, "status": status}, &reply)
}
