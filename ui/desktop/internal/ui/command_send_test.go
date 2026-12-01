package ui

import (
	"testing"
	"time"

	"seed-desktop/internal/config"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components/sidebar"
)

// busyChatWithStub 构造生成中的会话与可记录提示词的客户端。
func busyChatWithStub(t *testing.T) (*app, *chat, *renameStub) {
	t.Helper()
	stub := &renameStub{prompts: make(chan string, 4)}
	a := &app{side: sidebar.New(), config: config.Store{Path: t.TempDir() + "/settings.json"}}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.client = stub
	c.waiting = true
	c.commands = []session.Command{{Name: "goal-clear", Source: "extension"}}
	return a, c, stub
}

func TestSendExtensionCommandWhileBusy(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.draft = "/goal-clear"
	a.send(c, "/goal-clear")
	select {
	case got := <-stub.prompts:
		if got != "/goal-clear" {
			t.Fatalf("提示词 = %q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("生成中扩展命令应被发送")
	}
	if c.draft != "" {
		t.Fatalf("发送后草稿应清空：%q", c.draft)
	}
}

func TestSendModelPromptWhileBusyIgnored(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	a.send(c, "继续干活")
	select {
	case got := <-stub.prompts:
		t.Fatalf("生成中普通消息不应发送：%q", got)
	case <-time.After(50 * time.Millisecond):
	}
}

func TestRunGoalCommandWhileBusy(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.draft = "未发送的草稿"
	a.runGoalCommand(c, "/goal-clear")
	select {
	case got := <-stub.prompts:
		if got != "/goal-clear" {
			t.Fatalf("命令 = %q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("生成中 /goal 命令应被发送")
	}
	if c.draft != "未发送的草稿" {
		t.Fatalf("/goal 命令不应改动草稿：%q", c.draft)
	}
}
