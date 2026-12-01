package ui

import (
	"testing"

	"seed-desktop/internal/mention"
	"seed-desktop/internal/ui/components/sidebar"
)

// newMentionChat 返回带已建索引的会话，避免测试触发异步文件遍历。
func newMentionChat(draft string) (*app, *chat) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "/tmp/ws", 0, false)
	c.draft = draft
	c.mention = mentionState{
		workspace: c.workspace,
		loaded:    true,
		entries: []mention.Entry{
			{Path: "README.md"},
			{Path: "ui", Dir: true},
			{Path: "ui/build.go"},
			{Path: "ui/composer.go"},
			{Path: "ui/components/chat.go"},
			{Path: "docs/guide.md"},
		},
	}
	return a, c
}

func TestMentionViewFiltersAndResetsSelection(t *testing.T) {
	a, c := newMentionChat("@co")
	view := a.mentionView(c)
	if view == nil || len(view.Rows) != 2 {
		t.Fatalf("应显示两个名称匹配：%+v", view)
	}
	if view.Selected != 0 {
		t.Fatalf("初始选中项应为 0：%d", view.Selected)
	}
	if view.Rows[0].Name != "composer.go" || view.Rows[0].Detail != "ui" {
		t.Fatalf("候选行投影不符：%+v", view.Rows[0])
	}

	c.mention.selected = 1
	view = a.mentionView(c)
	if view.Selected != 1 {
		t.Fatalf("同一查询应保留选中项：%+v", view)
	}
	c.draft = "@com"
	view = a.mentionView(c)
	if view.Selected != 0 {
		t.Fatalf("查询变化应重置选中项：%+v", view)
	}
}

func TestMentionPickInsertsFileAndDirectory(t *testing.T) {
	a, c := newMentionChat("看 @ui")
	a.mentionView(c)
	result := a.pickMention(c, c.draft, 0)
	if result != "看 @ui/" || c.draft != result {
		t.Fatalf("目录应保留斜杠：%q", result)
	}
	// 插入目录后同一路径应继续列出子项。
	c.draft = "@ui/co"
	if rows := a.mentionRows(c, c.draft); len(rows) != 1 || rows[0].Path != "ui/composer.go" {
		t.Fatalf("目录内补全不符：%+v", rows)
	}
	result = a.pickMention(c, c.draft, -1)
	if result != "@ui/composer.go " {
		t.Fatalf("文件应追加空格：%q", result)
	}
}

func TestMentionDismissAndReopen(t *testing.T) {
	a, c := newMentionChat("@co")
	if a.mentionView(c) == nil {
		t.Fatal("查询应显示候选")
	}
	a.dismissMention(c, c.draft)
	if view := a.mentionView(c); view != nil {
		t.Fatalf("Esc 后同一查询应保持关闭：%+v", view)
	}
	c.draft = "@com"
	if view := a.mentionView(c); view == nil {
		t.Fatal("查询变化后应重新显示候选")
	}
}

func TestMentionMoveSyncsPendingQuery(t *testing.T) {
	a, c := newMentionChat("@")
	a.mentionView(c)
	// 编辑器内容可能领先于草稿：第一次移动应先同步新查询再移动。
	a.moveMention(c, "@ui/", 1)
	if c.mention.query != "ui/" || c.mention.selected != 1 {
		t.Fatalf("查询未同步或选中项未移动：query=%q selected=%d", c.mention.query, c.mention.selected)
	}
}

func TestMentionMoveClamps(t *testing.T) {
	a, c := newMentionChat("@")
	view := a.mentionView(c)
	if view == nil || len(view.Rows) == 0 {
		t.Fatal("空查询应列出顶层条目")
	}
	a.moveMention(c, c.draft, 99)
	if c.mention.selected != len(view.Rows)-1 {
		t.Fatalf("选中项应夹在下界：%d", c.mention.selected)
	}
	a.moveMention(c, c.draft, -99)
	if c.mention.selected != 0 {
		t.Fatalf("选中项应夹在上界：%d", c.mention.selected)
	}
}

func TestMentionWorkspaceChangeResetsIndex(t *testing.T) {
	a, c := newMentionChat("@co")
	c.mention.entries = nil
	c.mention.workspace = "/tmp/old"
	c.workspace = "/tmp/new"
	if view := a.mentionView(c); view != nil {
		t.Fatalf("切换工作区后应等待重新索引：%+v", view)
	}
	if c.mention.workspace != "/tmp/new" || c.mention.loaded {
		t.Fatalf("索引状态未重置：%+v", c.mention)
	}
}
