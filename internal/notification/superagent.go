package notification

import (
	"agentflow/internal/botinteraction"
	"agentflow/internal/domain"
	"agentflow/internal/superagent"
	"context"
	"log"
	"os"
	"time"
)

func (s *Service) watchAlerts(ctx context.Context) {
	if os.Getenv(superagent.Prefix+"ALERTS") != "1" || os.Getenv(superagent.Prefix+"PROJECT") == "" {
		return
	}
	ticker := time.NewTicker(10 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			a, err := superagent.Claim(ctx)
			if err != nil {
				log.Print("delivery alert claim failed")
				continue
			}
			if a.ID == "" {
				continue
			}
			status := s.sendAlert(ctx, a)
			if err := a.Finish(ctx, status); err != nil {
				log.Print("delivery alert receipt not recorded")
			}
		}
	}
}
func (s *Service) sendAlert(ctx context.Context, a superagent.Alert) string {
	origin, ok := s.Store.BotRunOrigin(a.Run)
	if !ok || !superagent.Protected(origin.ProjectID) || origin.ChatType != "group" {
		return "BLOCKED"
	}
	run, ok := s.Store.RunProgress(a.Run)
	if !ok || run.ExecutionContext.ProjectID != origin.ProjectID || run.ExecutionContext.SuperAgentGrant == "" || run.CancelRequested {
		return "BLOCKED"
	}
	c, err := s.Store.BotConversation(origin.ConversationID)
	if err != nil || c.ChatType != "group" || c.TopicRoot == "" || c.BotID != origin.ConfigID || c.ChatID != origin.ChatID {
		return "BLOCKED"
	}
	bot, err := s.Store.NotificationBot(c.BotID)
	if err != nil || !bot.Enabled || !bot.InteractionEnabled || bot.ProjectID != origin.ProjectID || bot.ChannelKind() != domain.BotChannelFeishu || bot.TenantState != domain.BotTenantLocked {
		return "BLOCKED"
	}
	label := map[string]string{"failed": "测试失败，请核对报告", "review": "收到评审意见", "comment": "收到任务补充"}[a.Kind]
	if label == "" {
		return "BLOCKED"
	}
	msg := botinteraction.OutboundMessage{InteractionID: a.ID, ChatID: c.ChatID, ChatType: "group", Text: label + " · " + a.Run + " " + s.runURL(a.Run), InThread: true, SendKey: a.ID[:min(len(a.ID), 32)]}
	msg.Route.MessageID = c.TopicRoot
	result := s.Interactions.Push(ctx, bot, msg)
	if result.Outcome == botinteraction.Delivered {
		return "SENT"
	}
	if result.Outcome == botinteraction.NotDelivered {
		return "BLOCKED"
	}
	return "UNKNOWN"
}
