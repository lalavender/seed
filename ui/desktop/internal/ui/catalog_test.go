package ui

import (
	"testing"

	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components/sidebar"
)

func newDraftApp(workspace string) *app {
	a := &app{side: sidebar.New()}
	a.rememberWorkspace(workspace)
	a.pending = newChat("draft", "新会话", workspace, 0, false)
	return a
}

func TestApplySessionsSelectsLatest(t *testing.T) {
	a := newDraftApp("~/x")
	a.applySessions("~/x", []session.Entry{
		{ID: "s1", Path: "/tmp/s1.jsonl", Title: "最近的会话"},
		{ID: "s2", Path: "/tmp/s2.jsonl", Title: "更早的会话"},
	}, true)
	if len(a.chats) != 2 || a.chats[0].sessionPath != "/tmp/s1.jsonl" {
		t.Fatalf("会话未按顺序填充：%+v", a.chats)
	}
	if a.pending != nil || a.selected != "s1" {
		t.Fatalf("未编辑草稿应让位给最近会话：pending=%v selected=%q", a.pending != nil, a.selected)
	}
}

func TestApplySessionsKeepsEditedDraft(t *testing.T) {
	a := newDraftApp("~/x")
	a.pending.draft = "输入中"
	a.applySessions("~/x", []session.Entry{{ID: "s1", Path: "/tmp/s1.jsonl", Title: "会话"}}, true)
	if a.pending == nil || a.selected != "" {
		t.Fatalf("已输入草稿应保留：pending=%v selected=%q", a.pending != nil, a.selected)
	}
}

func TestApplySessionsEmptyKeepsDraft(t *testing.T) {
	a := newDraftApp("~/x")
	a.applySessions("~/x", nil, true)
	if len(a.chats) != 0 || a.pending == nil {
		t.Fatalf("无历史会话时应保留草稿：chats=%d pending=%v", len(a.chats), a.pending != nil)
	}
}

func TestApplySessionsKeepsOtherWorkspaces(t *testing.T) {
	a := newDraftApp("~/x")
	other := newChat("o1", "其他项目", "~/y", 0, true)
	a.chats = []*chat{other}
	a.rememberWorkspace("~/y")
	a.applySessions("~/x", []session.Entry{{ID: "s1", Path: "/tmp/s1.jsonl", Title: "会话"}}, false)
	if len(a.chats) != 2 || a.chats[0].id != "s1" || a.chats[1] != other {
		t.Fatalf("其他工作区会话应保留：%+v", a.chats)
	}
	if a.selected != "" || a.pending == nil {
		t.Fatalf("非启动工作区不应抢占选择：selected=%q pending=%v", a.selected, a.pending != nil)
	}
}

func TestMergeSessionsKeepsAttachedAndAddsNew(t *testing.T) {
	a := newDraftApp("~/x")
	existing := newChat("draft-1", "新会话", "~/x", 0, false)
	existing.sessionPath = "/tmp/s1.jsonl"
	existing.attached = true
	other := newChat("o1", "其他项目", "~/y", 0, true)
	a.chats = []*chat{existing, other}
	a.mergeSessions("~/x", []session.Entry{
		{ID: "s1", Path: "/tmp/s1.jsonl", Title: "真实标题"},
		{ID: "s2", Path: "/tmp/s2.jsonl", Title: "新增会话"},
	})
	if len(a.chats) != 3 || a.chats[0] != existing || a.chats[1].id != "s2" || a.chats[2] != other {
		t.Fatalf("合并结果不符：%+v", a.chats)
	}
	if !existing.attached || existing.title != "真实标题" {
		t.Fatalf("已连接会话应保留并更新标题：%+v", existing)
	}
}

func TestMergeSessionsIgnoresPlaceholderTitle(t *testing.T) {
	a := newDraftApp("~/x")
	local := newChat("draft-1", "新会话", "~/x", 0, false)
	local.sessionPath = "/tmp/s1.jsonl"
	a.chats = []*chat{local}
	a.mergeSessions("~/x", []session.Entry{
		{ID: "s1", Path: "/tmp/s1.jsonl", Title: "未命名会话"},
	})
	if local.title != "新会话" || local.state.Title != "" {
		t.Fatalf("占位标题不应覆盖本地标题：%q/%q", local.title, local.state.Title)
	}
}

func TestMergeSessionsLeadsWithLocalAndKeepsRenamed(t *testing.T) {
	a := newDraftApp("~/x")
	local := newChat("draft-2", "新会话", "~/x", 0, false)
	renamed := newChat("s1", "本地命名", "~/x", 0, true)
	renamed.sessionPath = "/tmp/s1.jsonl"
	renamed.state.Title = "本地命名"
	a.chats = []*chat{renamed, local}
	a.mergeSessions("~/x", []session.Entry{
		{ID: "s1", Path: "/tmp/s1.jsonl", Title: "目录标题"},
	})
	if len(a.chats) != 2 || a.chats[0] != local || a.chats[1] != renamed {
		t.Fatalf("本地会话应保留并置前：%+v", a.chats)
	}
	if renamed.title != "本地命名" {
		t.Fatalf("已命名的标题不应被覆盖：%q", renamed.title)
	}
}

func TestApplySessionsSkipsSubagentEntries(t *testing.T) {
	a := newDraftApp("~/x")
	a.applySessions("~/x", []session.Entry{
		{ID: "s1", Path: "/tmp/s1.jsonl", Title: "主会话"},
		{ID: "sub-1", Path: "/tmp/s1-sub.jsonl", Title: "子会话",
			ParentSessionPath: "/tmp/s1.jsonl", ParentSessionKind: "subagent"},
		{ID: "child-2", Path: "/tmp/s1-child.jsonl", Title: "插件子会话",
			ParentSessionPath: "/tmp/s1.jsonl", ParentSessionKind: "plugin-x"},
	}, true)
	if len(a.chats) != 1 || a.chats[0].id != "s1" {
		t.Fatalf("子会话不应出现在侧栏：%+v", a.chats)
	}
}

func TestMergeSessionsSkipsSubagentEntries(t *testing.T) {
	a := newDraftApp("~/x")
	a.mergeSessions("~/x", []session.Entry{
		{ID: "s1", Path: "/tmp/s1.jsonl", Title: "主会话"},
		{ID: "sub-1", Path: "/tmp/s1-sub.jsonl", Title: "子会话",
			ParentSessionPath: "/tmp/s1.jsonl", ParentSessionKind: "subagent"},
		{ID: "child-2", Path: "/tmp/s1-child.jsonl", Title: "插件子会话",
			ParentSessionPath: "/tmp/s1.jsonl", ParentSessionKind: "plugin-x"},
	})
	if len(a.chats) != 1 || a.chats[0].id != "s1" {
		t.Fatalf("合并时也应跳过子会话：%+v", a.chats)
	}
}

// TestApplySessionsKeepsForkEntries 确认 fork 分支只带 parentSession、没有 kind，照常出现在侧栏。
func TestApplySessionsKeepsForkEntries(t *testing.T) {
	a := newDraftApp("~/x")
	a.applySessions("~/x", []session.Entry{
		{ID: "s1", Path: "/tmp/s1.jsonl", Title: "主会话"},
		{ID: "f1", Path: "/tmp/s1-fork.jsonl", Title: "分叉会话", ParentSessionPath: "/tmp/s1.jsonl"},
	}, true)
	if len(a.chats) != 2 || a.chats[1].id != "f1" {
		t.Fatalf("fork 分支应保留在侧栏：%+v", a.chats)
	}
}

// TestMergeSessionsKeepsForkEntries 确认合并路径同样保留 fork 分支。
func TestMergeSessionsKeepsForkEntries(t *testing.T) {
	a := newDraftApp("~/x")
	a.mergeSessions("~/x", []session.Entry{
		{ID: "f1", Path: "/tmp/s1-fork.jsonl", Title: "分叉会话", ParentSessionPath: "/tmp/s1.jsonl"},
	})
	if len(a.chats) != 1 || a.chats[0].id != "f1" {
		t.Fatalf("合并时 fork 分支不应被隐藏：%+v", a.chats)
	}
}

func TestApplySessionsIgnoresRemovedWorkspace(t *testing.T) {
	a := newDraftApp("~/x")
	a.side.Workspaces = []string{"~/y"}
	a.applySessions("~/x", []session.Entry{{ID: "s1", Path: "/tmp/s1.jsonl", Title: "会话"}}, false)
	if len(a.chats) != 0 {
		t.Fatalf("已移除工作区的会话不应加入：%+v", a.chats)
	}
}

func TestMergeSessionsIgnoresRemovedWorkspace(t *testing.T) {
	a := newDraftApp("~/x")
	a.side.Workspaces = []string{"~/y"}
	a.mergeSessions("~/x", []session.Entry{{ID: "s1", Path: "/tmp/s1.jsonl", Title: "会话"}})
	if len(a.chats) != 0 {
		t.Fatalf("已移除工作区的合并结果应被忽略：%+v", a.chats)
	}
}
