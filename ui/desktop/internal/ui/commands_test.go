package ui

import (
	"strings"
	"testing"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components/sidebar"
)

// newCommandChat 构造斜杠命令与分支操作测试用的会话语境。
func newCommandChat() (*app, *chat) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "/tmp/ws", 0, false)
	return a, c
}

func TestMergeCommandsPrefersBuiltin(t *testing.T) {
	merged := mergeCommands([]session.Command{
		{Name: "compact", Description: "服务端同名"},
		{Name: "review", Source: "extension"},
	})
	if len(merged) != 3 || merged[0].Name != "compact" || merged[0].Source != "builtin" {
		t.Fatalf("内置命令应优先且在前：%+v", merged)
	}
	if merged[2].Name != "review" {
		t.Fatalf("服务端命令应接在后面：%+v", merged)
	}
}

func TestRunBuiltinSessionCommand(t *testing.T) {
	a, c := newCommandChat()
	c.state.Blocks = []domain.Block{{ID: "u1", Kind: domain.BlockUser, Text: "问题"}}
	if !a.runBuiltinCommand(c, "/session") {
		t.Fatal("应识别 /session")
	}
	found := false
	for _, block := range c.state.Blocks {
		if block.Kind == domain.BlockNotice && strings.Contains(block.Text, "会话：") {
			found = true
		}
	}
	if !found {
		t.Fatalf("应写入会话信息：%+v", c.state.Blocks)
	}
}

func TestRunBuiltinCompactWithoutClient(t *testing.T) {
	a, c := newCommandChat()
	if !a.runBuiltinCommand(c, "/compact") {
		t.Fatal("应识别 /compact")
	}
	if c.pendingCompact == nil || *c.pendingCompact != "" {
		t.Fatalf("未连接时应排队压缩：%+v", c.pendingCompact)
	}
	if len(c.state.Blocks) != 0 {
		t.Fatalf("排队压缩不应写入错误：%+v", c.state.Blocks)
	}
}

func TestRunBuiltinCommandRejectsOthers(t *testing.T) {
	a, c := newCommandChat()
	if a.runBuiltinCommand(c, "/goal clear") {
		t.Fatal("扩展命令不应由本地处理")
	}
	if a.runBuiltinCommand(c, "普通消息") {
		t.Fatal("非命令不应处理")
	}
}

func TestExtensionCommand(t *testing.T) {
	_, c := newCommandChat()
	cases := []struct {
		text     string
		commands []session.Command
		want     bool
	}{
		{"/goal-clear", []session.Command{{Name: "goal-clear", Source: "extension"}}, true},
		{"/goal-clear", nil, false}, // 命令未发现时不猜测
		{"/goal clear", []session.Command{{Name: "goal-clear", Source: "extension"}}, false},
		{"/goal", []session.Command{{Name: "goal", Source: "extension"}}, true},
		{"/goal", []session.Command{{Name: "goal", Source: "prompt"}}, false},
		{"/review src", []session.Command{{Name: "review", Source: "extension"}}, true},
		{"/skill:pdf", []session.Command{{Name: "skill:pdf", Source: "skill"}}, false},
		{"/compact", []session.Command{{Name: "compact", Source: "builtin"}}, false},
		{"普通消息", []session.Command{{Name: "goal", Source: "extension"}}, false},
	}
	for _, tt := range cases {
		c.commands = tt.commands
		if got := extensionCommand(c, tt.text); got != tt.want {
			t.Fatalf("extensionCommand(%q) = %v，期望 %v", tt.text, got, tt.want)
		}
	}
}
