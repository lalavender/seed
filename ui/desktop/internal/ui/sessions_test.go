package ui

import (
	"path/filepath"
	"testing"
	"time"

	"seed-desktop/internal/config"
	"seed-desktop/internal/domain"
	"seed-desktop/internal/ui/components/sidebar"
)

func TestStartPendingKeepsSidebar(t *testing.T) {
	a := &app{
		chats:    []*chat{newChat("s1", "已有消息", "~/x", 0, false)},
		selected: "s1",
		side:     sidebar.New(),
	}
	a.chats[0].state.Blocks = []domain.Block{{ID: "b1", Kind: domain.BlockUser, Text: "hi"}}
	a.startPending("~/x")
	if a.pending == nil || len(a.chats) != 1 {
		t.Fatalf("应进入草稿态且不建侧栏条目：pending=%v chats=%d", a.pending != nil, len(a.chats))
	}
	if a.current() != a.pending {
		t.Fatal("当前会话应为草稿")
	}
	a.startPending("~/x")
	if a.pending == nil || len(a.chats) != 1 {
		t.Fatalf("重复点击不应再建草稿：pending=%v chats=%d", a.pending != nil, len(a.chats))
	}
}

func TestStartPendingNoopWhenCurrentEmpty(t *testing.T) {
	a := &app{
		chats:    []*chat{newChat("s1", "空会话", "~/x", 0, false)},
		selected: "s1",
		side:     sidebar.New(),
	}
	a.startPending("~/x")
	if a.pending != nil {
		t.Fatal("当前会话未发送消息时不应新建草稿")
	}
}

func TestStartPendingClosesAbandonedDraft(t *testing.T) {
	old := newChat("draft-old", "新会话", "~/x", 0, false)
	stub := &renameStub{closed: make(chan struct{}, 1)}
	old.client = stub
	a := &app{side: sidebar.New(), pending: old}
	a.startPending("~/y")
	if a.pending == old || a.pending == nil || a.pending.workspace != "~/y" {
		t.Fatalf("应替换为其他工作区的草稿：%+v", a.pending)
	}
	select {
	case <-stub.closed:
	case <-time.After(time.Second):
		t.Fatal("被替换的草稿客户端未关闭")
	}
}

func TestAdoptPendingAddsChat(t *testing.T) {
	a := &app{
		chats:    []*chat{newChat("s1", "已有消息", "~/x", 0, false)},
		selected: "s1",
		side:     sidebar.New(),
	}
	a.chats[0].state.Blocks = []domain.Block{{ID: "b1", Kind: domain.BlockUser, Text: "hi"}}
	a.startPending("~/x")
	p := a.pending
	a.adoptPending(p)
	if a.pending != nil || len(a.chats) != 2 || a.chats[0] != p || a.selected != p.id {
		t.Fatalf("草稿应落入侧栏并选中：pending=%v chats=%d selected=%s",
			a.pending != nil, len(a.chats), a.selected)
	}
	if a.current() != p {
		t.Fatal("落库后当前会话应为新会话")
	}
}

func TestResizeSidebarClampsToMax(t *testing.T) {
	a := &app{side: sidebar.New()}
	a.resizeSidebar(1000)
	if a.side.Width != sidebar.MaxWidth {
		t.Fatalf("宽度应限制在上限：%v", a.side.Width)
	}
	a.resizeSidebar(20)
	if a.side.Width != sidebar.MaxWidth || a.side.Collapsed {
		t.Fatalf("上限后继续拖动不应变化：%v", a.side.Width)
	}
}

func TestResizeSidebarCollapsesBelowMin(t *testing.T) {
	a := &app{side: sidebar.New()}
	a.resizeSidebar(-(sidebar.DefaultWidth - sidebar.MinWidth) - 1)
	if !a.side.Collapsed {
		t.Fatal("低于最小宽度应直接收起")
	}
}

func TestResizeSidebarExpandsFromCollapsed(t *testing.T) {
	a := &app{side: sidebar.New()}
	a.side.Width = 240
	a.side.Collapsed = true
	a.resizeSidebar(3)
	if a.side.Collapsed || a.side.Width != 240 {
		t.Fatalf("收起时右拖应展开并恢复宽度：width=%v collapsed=%v", a.side.Width, a.side.Collapsed)
	}
}

func TestResizeSidebarCollapsedLeftDragIgnored(t *testing.T) {
	a := &app{side: sidebar.New()}
	a.side.Width = 240
	a.side.Collapsed = true
	a.resizeSidebar(-3)
	if !a.side.Collapsed || a.side.Width != 240 {
		t.Fatalf("收起时左拖不应变化：width=%v collapsed=%v", a.side.Width, a.side.Collapsed)
	}
}

func TestNavTogglesPersist(t *testing.T) {
	store := config.Store{Path: filepath.Join(t.TempDir(), "settings.json")}
	defaultWorkspace := t.TempDir()
	a := newApp(Options{DefaultWorkspace: defaultWorkspace}, store)
	c := newChat("s1", "会话", "~/x", 0, false)
	a.chats = []*chat{c}
	a.selected = "s1"
	a.rememberWorkspace("~/x")
	a.toggleProjectPin("~/x")
	a.toggleSessionPin("s1")
	a.toggleSessionArchive("s1")
	a.beginProjectRename("~/x")
	a.side.RenameDraft = "别名项目"
	a.confirmRename()
	a.toggleShowArchived("~/x")
	a.setApproval("manual")
	a.resizeSidebar(30)
	a.toggleProject("~/x")
	a.toggleSidebar()
	restored := newApp(Options{DefaultWorkspace: defaultWorkspace}, store)
	if !restored.side.PinnedProjects["~/x"] || !restored.side.PinnedSessions["s1"] ||
		!restored.side.Archived["s1"] || !restored.side.CollapsedProjects["~/x"] ||
		restored.side.Aliases["~/x"] != "别名项目" || !restored.side.ShowArchived["~/x"] ||
		restored.approval != "manual" ||
		!restored.side.Collapsed || restored.side.Width != 282 {
		t.Fatalf("侧栏状态未恢复：%+v collapsed=%v width=%v approval=%q",
			restored.side, restored.side.Collapsed, restored.side.Width, restored.approval)
	}
}
