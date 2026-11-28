package ui

import (
	"os"
	"path/filepath"
	"testing"

	"seed-desktop/internal/config"
	"seed-desktop/internal/ui/components/sidebar"
)

func TestAddWorkspacePersistsAndDeduplicates(t *testing.T) {
	store := config.Store{Path: filepath.Join(t.TempDir(), "settings.json")}
	a := &app{side: sidebar.New(), config: store}
	dir := t.TempDir()
	a.addWorkspace(dir)
	a.addWorkspace(dir)
	want := sidebar.NormalizeWorkspace(dir)
	if len(a.side.Workspaces) != 1 || a.side.Workspaces[0] != want {
		t.Fatalf("工作区未去重：%v", a.side.Workspaces)
	}
	saved := store.Load()
	if len(saved.Desktop.Workspaces) != 1 || saved.Desktop.Workspaces[0] != want {
		t.Fatalf("工作区未持久化：%+v", saved)
	}
}

func TestRemoveWorkspaceKeepsFilesAndSelectsNeighbor(t *testing.T) {
	store := config.Store{Path: filepath.Join(t.TempDir(), "settings.json")}
	a := &app{side: sidebar.New(), config: store}
	dir := t.TempDir()
	file := filepath.Join(dir, "s.jsonl")
	if err := os.WriteFile(file, []byte("{}\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	a.rememberWorkspace(dir)
	a.rememberWorkspace("/tmp/other-ws")
	removed := newChat("s1", "会话", dir, 0, true)
	removed.sessionPath = file
	other := newChat("s2", "其他", "/tmp/other-ws", 0, true)
	a.chats = []*chat{removed, other}
	a.selected = "s1"
	sidebar.RemoveNow(a, &a.side, dir)
	if len(a.side.Workspaces) != 1 || a.side.Workspaces[0] != "/tmp/other-ws" {
		t.Fatalf("工作区未移除：%v", a.side.Workspaces)
	}
	if len(a.chats) != 1 || a.chats[0] != other {
		t.Fatalf("会话未移除：%+v", a.chats)
	}
	if a.selected != "s2" {
		t.Fatalf("未选中邻近会话：%q", a.selected)
	}
	if _, err := os.Stat(file); err != nil {
		t.Fatalf("磁盘文件不应删除：%v", err)
	}
	if saved := store.Load(); len(saved.Desktop.Workspaces) != 1 || saved.Desktop.Workspaces[0] != "/tmp/other-ws" {
		t.Fatalf("配置未更新：%+v", saved)
	}
}

func TestRemoveLastWorkspaceIgnored(t *testing.T) {
	a := &app{side: sidebar.New(), config: config.Store{
		Path: filepath.Join(t.TempDir(), "settings.json"),
	}}
	a.rememberWorkspace("/tmp/only-ws")
	sidebar.RemoveNow(a, &a.side, "/tmp/only-ws")
	if len(a.side.Workspaces) != 1 || a.side.Workspaces[0] != "/tmp/only-ws" {
		t.Fatalf("最后一个工作区不应移除：%v", a.side.Workspaces)
	}
}

func TestRemoveWorkspaceReplacesDraft(t *testing.T) {
	a := &app{side: sidebar.New(), config: config.Store{
		Path: filepath.Join(t.TempDir(), "settings.json"),
	}}
	a.rememberWorkspace("/tmp/removed-ws")
	a.rememberWorkspace("/tmp/keep-ws")
	a.pending = newDraft("/tmp/removed-ws")
	sidebar.RemoveNow(a, &a.side, "/tmp/removed-ws")
	if a.pending == nil || a.pending.workspace != "/tmp/keep-ws" {
		t.Fatalf("草稿应迁移到剩余工作区：%+v", a.pending)
	}
}
