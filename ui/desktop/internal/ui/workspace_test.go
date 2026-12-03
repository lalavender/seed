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

func TestRemoveLastWorkspaceFallsBackToDefault(t *testing.T) {
	store := config.Store{Path: filepath.Join(t.TempDir(), "settings.json")}
	defaultDir := filepath.Join(t.TempDir(), ".seed", "workspace")
	a := &app{
		side:                     sidebar.New(),
		config:                   store,
		defaultWorkspaceOverride: defaultDir,
	}
	a.rememberWorkspace("/tmp/only-ws")
	sidebar.RemoveNow(a, &a.side, "/tmp/only-ws")
	want := sidebar.NormalizeWorkspace(defaultDir)
	if len(a.side.Workspaces) != 1 || a.side.Workspaces[0] != want {
		t.Fatalf("移除最后工作区后应使用默认工作区：%v", a.side.Workspaces)
	}
	if a.pending == nil || a.pending.workspace != want {
		t.Fatalf("草稿应迁移到默认工作区：%+v", a.pending)
	}
	if saved := store.Load(); len(saved.Desktop.Workspaces) != 1 || saved.Desktop.Workspaces[0] != want {
		t.Fatalf("默认工作区未写入配置：%+v", saved)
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

func TestNewAppDoesNotReAddRemovedLaunchWorkspace(t *testing.T) {
	store := config.Store{Path: filepath.Join(t.TempDir(), "settings.json")}
	removed := t.TempDir()
	keep := t.TempDir()
	if err := store.SaveDesktop(config.DesktopSettings{Workspaces: []string{keep}}); err != nil {
		t.Fatal(err)
	}
	a := newApp(Options{Workspace: removed}, store)
	want := sidebar.NormalizeWorkspace(keep)
	if len(a.side.Workspaces) != 1 || a.side.Workspaces[0] != want {
		t.Fatalf("启动工作区不应重新加入已移除的工作区：%v", a.side.Workspaces)
	}
	if a.pending == nil || a.pending.workspace != want {
		t.Fatalf("草稿应使用保留的工作区：%+v", a.pending)
	}
}

func TestNewAppUsesDefaultWorkspaceOnFirstRun(t *testing.T) {
	store := config.Store{Path: filepath.Join(t.TempDir(), "settings.json")}
	defaultDir := filepath.Join(t.TempDir(), ".seed", "workspace")
	a := newApp(Options{DefaultWorkspace: defaultDir}, store)
	want := sidebar.NormalizeWorkspace(defaultDir)
	if len(a.side.Workspaces) != 1 || a.side.Workspaces[0] != want {
		t.Fatalf("首次启动应使用默认工作区：%v", a.side.Workspaces)
	}
	if a.pending == nil || a.pending.workspace != want {
		t.Fatalf("首次启动草稿应使用默认工作区：%+v", a.pending)
	}
	if _, err := os.Stat(defaultDir); err != nil {
		t.Fatalf("默认工作区未创建：%v", err)
	}
}

func TestNewAppUsesExplicitWorkspaceOnFirstRun(t *testing.T) {
	store := config.Store{Path: filepath.Join(t.TempDir(), "settings.json")}
	launch := t.TempDir()
	defaultDir := t.TempDir()
	a := newApp(Options{Workspace: launch, DefaultWorkspace: defaultDir}, store)
	want := sidebar.NormalizeWorkspace(launch)
	if len(a.side.Workspaces) != 1 || a.side.Workspaces[0] != want {
		t.Fatalf("显式工作区应优先于默认工作区：%v", a.side.Workspaces)
	}
	if a.pending == nil || a.pending.workspace != want {
		t.Fatalf("显式工作区应作为草稿工作区：%+v", a.pending)
	}
}

func TestPrepareDefaultWorkspaceUsesHome(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("USERPROFILE", home)
	got := prepareDefaultWorkspace("")
	want := filepath.Join(home, ".seed", "workspace")
	if got != want {
		t.Fatalf("默认工作区 = %q，期望 %q", got, want)
	}
	if _, err := os.Stat(want); err != nil {
		t.Fatalf("默认工作区未创建：%v", err)
	}
}

func TestNewAppUsesLaunchWorkspaceWhenStillSaved(t *testing.T) {
	store := config.Store{Path: filepath.Join(t.TempDir(), "settings.json")}
	other := t.TempDir()
	launch := t.TempDir()
	if err := store.SaveDesktop(config.DesktopSettings{
		Workspaces: []string{other, launch},
	}); err != nil {
		t.Fatal(err)
	}
	a := newApp(Options{Workspace: launch}, store)
	want := sidebar.NormalizeWorkspace(launch)
	if len(a.side.Workspaces) != 2 {
		t.Fatalf("已保存的工作区数量不符：%v", a.side.Workspaces)
	}
	if a.pending == nil || a.pending.workspace != want {
		t.Fatalf("启动工作区仍在列表中时应作为草稿工作区：%+v", a.pending)
	}
}

func TestRemovedWorkspaceStaysRemovedAfterRestart(t *testing.T) {
	store := config.Store{Path: filepath.Join(t.TempDir(), "settings.json")}
	removed := t.TempDir()
	keep := t.TempDir()
	if err := store.SaveDesktop(config.DesktopSettings{
		Workspaces: []string{removed, keep},
	}); err != nil {
		t.Fatal(err)
	}
	a := newApp(Options{}, store)
	wantRemoved := sidebar.NormalizeWorkspace(removed)
	wantKeep := sidebar.NormalizeWorkspace(keep)
	sidebar.RemoveNow(a, &a.side, wantRemoved)

	restarted := newApp(Options{}, store)
	if len(restarted.side.Workspaces) != 1 || restarted.side.Workspaces[0] != wantKeep {
		t.Fatalf("重启后已移除的工作区不应出现：%v", restarted.side.Workspaces)
	}
	if restarted.pending == nil || restarted.pending.workspace != wantKeep {
		t.Fatalf("重启后草稿应使用剩余工作区：%+v", restarted.pending)
	}
}
