package ui

import (
	"testing"

	"seed-desktop/internal/ui/components/sidebar"
)

func TestProjectsKeepEmptyWorkspace(t *testing.T) {
	a := &app{chats: []*chat{newChat("s1", "会话", "~/x", 0, false)}}
	a.side = sidebar.New()
	a.side.Workspaces = []string{"~/x", "~/y"}
	projects, index := a.projects()
	if len(projects) != 2 {
		t.Fatalf("空项目应保留：projects=%d", len(projects))
	}
	if p := projects[index["~/y"]]; len(p.Sessions) != 0 {
		t.Fatalf("~/y 不应有会话：%d", len(p.Sessions))
	}
}

func TestAdoptPendingRemembersWorkspace(t *testing.T) {
	a := &app{side: sidebar.New()}
	a.pending = newChat("s9", "新会话", "~/z", 0, false)
	a.adoptPending(a.pending)
	if len(a.side.Workspaces) != 1 || a.side.Workspaces[0] != "~/z" {
		t.Fatalf("工作区未记录：%v", a.side.Workspaces)
	}
}
