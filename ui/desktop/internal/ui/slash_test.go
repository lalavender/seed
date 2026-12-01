package ui

import (
	"testing"

	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components/sidebar"
)

func newSlashChat() (*app, *chat) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "/tmp/ws", 0, false)
	c.commands = []session.Command{
		{Name: "compact", Source: "builtin"},
		{Name: "session", Source: "builtin"},
		{Name: "review", Source: "extension"},
	}
	c.draft = "/"
	return a, c
}

func TestSlashMoveAndPick(t *testing.T) {
	a, c := newSlashChat()
	a.moveSlash(c, "/", 1)
	if c.slash.selected != 1 {
		t.Fatalf("下移应选中第二项：%d", c.slash.selected)
	}
	if text := a.pickSlash(c, "/"); text != "/session " || c.draft != text {
		t.Fatalf("应插入选中命令：%q draft=%q", text, c.draft)
	}
}

func TestSlashQueryChangeResetsSelection(t *testing.T) {
	a, c := newSlashChat()
	c.slash.selected = 2
	a.moveSlash(c, "/re", 0)
	if c.slash.query != "re" || c.slash.selected != 0 {
		t.Fatalf("查询变化应重置选中项：query=%q selected=%d", c.slash.query, c.slash.selected)
	}
	if matches := a.pickSlash(c, "/re"); matches != "/review " {
		t.Fatalf("应插入唯一匹配：%q", matches)
	}
}

func TestSlashClampsAndEmptyMatches(t *testing.T) {
	a, c := newSlashChat()
	a.moveSlash(c, "/", 99)
	if c.slash.selected != len(c.commands)-1 {
		t.Fatalf("选中项应停在下界：%d", c.slash.selected)
	}
	a.moveSlash(c, "/", -99)
	if c.slash.selected != 0 {
		t.Fatalf("选中项应停在上界：%d", c.slash.selected)
	}
	if text := a.pickSlash(c, "/zz"); text != "" {
		t.Fatalf("无匹配时不应插入：%q", text)
	}
}

func TestSlashDismissAndReopen(t *testing.T) {
	a, c := newSlashChat()
	if a.slashView(c) == nil {
		t.Fatal("斜杠输入应显示候选")
	}
	a.dismissSlash(c, "/")
	if view := a.slashView(c); view != nil {
		t.Fatalf("Esc 后同一查询应保持关闭：%+v", view)
	}
	c.draft = "/s"
	if view := a.slashView(c); view == nil {
		t.Fatal("查询变化后应重新显示候选")
	}
}

func TestSlashViewResetsWhenInactive(t *testing.T) {
	a, c := newSlashChat()
	a.moveSlash(c, "/", 1)
	c.draft = "普通文本"
	if view := a.slashView(c); view != nil {
		t.Fatalf("非斜杠输入不应显示候选：%+v", view)
	}
	if c.slash.selected != 0 || c.slash.query != "" {
		t.Fatalf("离开斜杠输入应重置状态：%+v", c.slash)
	}
}
