package ui

import (
	"os"
	"path/filepath"
	"testing"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components"
	panelui "seed-desktop/internal/ui/components/panel"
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

func TestSlashFuzzyMatchesAndPicks(t *testing.T) {
	a, c := newSlashChat()
	c.commands = append(c.commands, session.Command{Name: "poteto-mode", Source: "extension"})
	c.draft = "/mode"
	if text := a.pickSlash(c, "/mode"); text != "/poteto-mode " || c.draft != text {
		t.Fatalf("模糊查询应能补全：%q draft=%q", text, c.draft)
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

func TestSlashQueryAfterContentPreservesPrefix(t *testing.T) {
	a, c := newSlashChat()
	c.draft = "先写点东西 /re"
	if view := a.slashView(c); view == nil {
		t.Fatal("内容后的斜杠应显示候选")
	}
	if text := a.pickSlash(c, c.draft); text != "先写点东西 /review " || c.draft != text {
		t.Fatalf("补全应保留斜杠前内容：text=%q draft=%q", text, c.draft)
	}
}

func TestSlashQueryAtLineStart(t *testing.T) {
	a, c := newSlashChat()
	c.draft = "第一行\n/s"
	if view := a.slashView(c); view == nil {
		t.Fatal("行首斜杠应显示候选")
	}
	if text := a.pickSlash(c, c.draft); text != "第一行\n/session " {
		t.Fatalf("行首斜杠补全不符：%q", text)
	}
}

func TestInsertSlashCommandPreservesDraft(t *testing.T) {
	a, c := newSlashChat()
	c.draft = "先写点东西 /re"
	a.insertCommand(c, "review")
	if c.draft != "先写点东西 /review " {
		t.Fatalf("点击候选应保留斜杠前内容：%q", c.draft)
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

// 技能命令的文档动作接到右侧面板预览：动作存在，执行后面板打开该文件。
func TestSlashCommandDocOpensPanel(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "SKILL.md")
	if err := os.WriteFile(path, []byte("# 技能\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", dir, 0, false)
	c.commands = []session.Command{{Name: "skill:pdf", Source: "skill", SourcePath: path}}
	m := a.model(c, components.NewPalette(myui.LightTheme()))
	if m.Actions.OpenPanelFile == nil {
		t.Fatal("技能命令的文档动作未接线")
	}
	m.Actions.OpenPanelFile(path)
	view := panelui.ViewOf(&c.panel, dir, 0, 0, false, a)
	if view == nil || !view.File || view.FilePath != path {
		t.Fatalf("技能文档未在面板打开：%+v", view)
	}
}

// 输入框已有内容、光标在开头斜杠后时，候选仍应触发，补全不能吞掉后面的内容。
func TestSlashQueryAtCursorPreservesTrailingContent(t *testing.T) {
	a, c := newSlashChat()
	c.draft = "/先写点东西"
	c.cursor = 1
	if view := a.slashView(c); view == nil {
		t.Fatal("光标在开头斜杠后应显示候选")
	}
	if text := a.pickSlash(c, c.draft); text != "/compact 先写点东西" || c.draft != text {
		t.Fatalf("补全应保留斜杠后的内容：text=%q draft=%q", text, c.draft)
	}
}

// 输入框已有内容、光标在末尾输入斜杠时，补全应把命令放到开头，内容变成参数。
func TestSlashQueryAtEndOfContentPrependsCommand(t *testing.T) {
	a, c := newSlashChat()
	c.draft = "先写点东西/"
	c.cursor = len([]rune(c.draft))
	if view := a.slashView(c); view == nil {
		t.Fatal("末尾斜杠应显示候选")
	}
	if text := a.pickSlash(c, c.draft); text != "/compact 先写点东西" || c.draft != text {
		t.Fatalf("补全应把命令放到开头：text=%q draft=%q", text, c.draft)
	}
}

// 末尾斜杠出现在 URL 或路径里时不应触发候选。
func TestSlashQueryAtEndOfURLDoesNotTrigger(t *testing.T) {
	a, c := newSlashChat()
	for _, draft := range []string{"https://example.com/", "src/main/"} {
		c.draft = draft
		c.cursor = len([]rune(draft))
		if view := a.slashView(c); view != nil {
			t.Fatalf("%q 不应显示候选：%+v", draft, view)
		}
	}
}

// 点击候选补全末尾斜杠时，命令同样放到开头。
func TestInsertSlashCommandAtEndPrepends(t *testing.T) {
	a, c := newSlashChat()
	c.draft = "先写点东西/"
	c.cursor = len([]rune(c.draft))
	a.insertCommand(c, "review")
	if c.draft != "/review 先写点东西" {
		t.Fatalf("点击补全应把命令放到开头：%q", c.draft)
	}
}
