package ui

import (
	"testing"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/ui/components/sidebar"
)

func TestSendQueuesWhileConnecting(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.attached = true
	c.connecting = true
	a.chats = []*chat{c}
	a.selected = c.id
	a.send(c, "第一条")
	a.send(c, "第二条")
	if c.pendingPrompt != "第一条\n第二条" {
		t.Fatalf("连接中应排队：%q", c.pendingPrompt)
	}
	if c.waiting || len(c.state.Blocks) != 0 {
		t.Fatalf("排队时不应进入生成：waiting=%v blocks=%d", c.waiting, len(c.state.Blocks))
	}
}

func TestStatusConnecting(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.connecting = true
	if got := a.status(c); got != "连接中" {
		t.Fatalf("status = %q", got)
	}
}

func TestSyncTitleFromUser(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "新会话", "~/x", 0, false)
	c.state = domain.Reduce(c.state, domain.MessageStarted{
		Message: domain.Message{Role: domain.RoleUser, Text: "分析依赖图\n补充说明"},
	})
	a.syncTitleFromUser(c)
	if c.displayTitle() != "分析依赖图" {
		t.Fatalf("首条消息标题未同步：%q", c.displayTitle())
	}
	renamed := newChat("s2", "旧标题", "~/x", 0, false)
	renamed.state.Title = "正式名称"
	renamed.state = domain.Reduce(renamed.state, domain.MessageStarted{
		Message: domain.Message{Role: domain.RoleUser, Text: "后续消息"},
	})
	a.syncTitleFromUser(renamed)
	if renamed.displayTitle() != "正式名称" {
		t.Fatalf("已命名标题不应被覆盖：%q", renamed.displayTitle())
	}
}
