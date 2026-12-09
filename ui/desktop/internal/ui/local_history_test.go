package ui

import (
	"testing"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components/sidebar"
)

// TestApplyHistoryRendersIdleChat 确认没有 RPC 客户端时也能用本地历史渲染会话。
func TestApplyHistoryRendersIdleChat(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "目录标题", "~/x", 0, true)
	c.sessionPath = "/tmp/s1.jsonl"
	history := session.History{
		Messages: []domain.Message{
			{Role: domain.RoleUser, Text: "问题"},
			{Role: domain.RoleAssistant, Text: "回答"},
		},
		Title:         "会话标题",
		ThinkingLevel: "high",
		Model:         &session.Model{Provider: "p", ID: "m"},
	}
	a.applyHistory(c, c.sessionPath, history)
	if len(c.state.Blocks) != 2 {
		t.Fatalf("历史未渲染：%+v", c.state.Blocks)
	}
	if c.displayTitle() != "会话标题" || c.state.ThinkingLevel != "high" {
		t.Fatalf("元信息未应用：%q/%q", c.displayTitle(), c.state.ThinkingLevel)
	}
	if len(c.models) != 1 || c.models[0].ID != "m" {
		t.Fatalf("模型未应用：%+v", c.models)
	}
	if len(c.history) != 1 || c.history[0] != "问题" {
		t.Fatalf("输入历史未还原：%+v", c.history)
	}
}

// TestApplyHistoryKeepsLoadedTranscript 确认已有转录不被迟到的本地历史覆盖。
func TestApplyHistoryKeepsLoadedTranscript(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, true)
	c.sessionPath = "/tmp/s1.jsonl"
	c.state = domain.Restore([]domain.Message{{Role: domain.RoleUser, Text: "现场消息"}})
	a.applyHistory(c, c.sessionPath, session.History{
		Messages: []domain.Message{{Role: domain.RoleUser, Text: "磁盘消息"}},
	})
	if len(c.state.Blocks) != 1 || c.state.Blocks[0].Text != "现场消息" {
		t.Fatalf("现场转录被覆盖：%+v", c.state.Blocks)
	}
}

// TestApplyHistoryIgnoresStalePath 确认切换会话后旧路径的读取结果被丢弃。
func TestApplyHistoryIgnoresStalePath(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, true)
	c.sessionPath = "/tmp/new.jsonl"
	a.applyHistory(c, "/tmp/old.jsonl", session.History{
		Messages: []domain.Message{{Role: domain.RoleUser, Text: "旧会话"}},
	})
	if len(c.state.Blocks) != 0 {
		t.Fatalf("旧路径结果不应写入：%+v", c.state.Blocks)
	}
}
