package ui

import (
	"testing"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/fonts"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components/sidebar"
	"seed-desktop/internal/ui/settings"
)

// 斜杠命令补全后光标应停在命令末尾，下一次输入追加在命令之后。
func TestLayoutSlashCompletionCaretAtEnd(t *testing.T) {
	a := &app{side: sidebar.New(), settings: settings.State{Font: fonts.UI}}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.commands = []session.Command{
		{Name: "compact", Source: "builtin"},
		{Name: "session", Source: "builtin"},
	}
	c.commandsLoaded = true
	c.draft = "/"
	a.chats = []*chat{c}
	a.selected = c.id

	tt := myui.NewTester(a.layout, 1180, 780)
	tt.Type("s")
	tt.Frame()
	tt.Key(0, myui.KeyEnter)
	if c.draft != "/session " {
		t.Fatalf("Enter 应补全选中命令：draft=%q", c.draft)
	}
	tt.Type("x")
	if c.draft != "/session x" {
		t.Fatalf("补全后输入应追加在命令末尾：draft=%q", c.draft)
	}
}
