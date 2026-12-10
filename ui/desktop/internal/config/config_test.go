package config

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestSaveLoadRoundTrip(t *testing.T) {
	store := Store{Path: filepath.Join(t.TempDir(), "nested", "settings.json")}
	want := Settings{
		Desktop: DesktopSettings{
			Font:              "JetBrains Mono",
			Workspaces:        []string{"/tmp/a", "/tmp/b"},
			PinnedProjects:    []string{"/tmp/a"},
			PinnedSessions:    []string{"s1"},
			ArchivedSessions:  []string{"s2"},
			CollapsedProjects: []string{"/tmp/b"},
			Aliases:           map[string]string{"/tmp/a": "项目甲"},
			ShowArchived:      []string{"/tmp/b"},
			ThinkingByModel:   map[string]string{"anthropic/claude": "high"},
			Approval:          "manual",
			SidebarCollapsed:  true,
			SidebarWidth:      282,
		},
		Default: map[string]json.RawMessage{"theme": json.RawMessage(`"dark"`)},
	}
	if err := store.Save(want); err != nil {
		t.Fatalf("保存失败：%v", err)
	}
	got := store.Load()
	desktop := got.Desktop
	if desktop.Font != want.Desktop.Font || len(desktop.Workspaces) != 2 ||
		desktop.Workspaces[1] != "/tmp/b" {
		t.Fatalf("配置未恢复：%+v", desktop)
	}
	if len(desktop.PinnedProjects) != 1 || len(desktop.PinnedSessions) != 1 ||
		len(desktop.ArchivedSessions) != 1 || len(desktop.CollapsedProjects) != 1 ||
		desktop.Aliases["/tmp/a"] != "项目甲" || len(desktop.ShowArchived) != 1 ||
		desktop.ThinkingByModel["anthropic/claude"] != "high" ||
		desktop.Approval != "manual" ||
		!desktop.SidebarCollapsed || desktop.SidebarWidth != 282 {
		t.Fatalf("侧栏状态未恢复：%+v", desktop)
	}
	if string(got.Default["theme"]) != `"dark"` {
		t.Fatalf("默认设置未保留：%s", got.Default["theme"])
	}
}

func TestSaveDesktopPreservesDefault(t *testing.T) {
	store := Store{Path: filepath.Join(t.TempDir(), "settings.json")}
	initial := Settings{
		Desktop: DesktopSettings{Font: "旧字体"},
		Default: map[string]json.RawMessage{"theme": json.RawMessage(`"dark"`)},
	}
	if err := store.Save(initial); err != nil {
		t.Fatal(err)
	}
	if err := store.SaveDesktop(DesktopSettings{Font: "新字体"}); err != nil {
		t.Fatal(err)
	}
	got := store.Load()
	if got.Desktop.Font != "新字体" {
		t.Fatalf("桌面设置未更新：%+v", got.Desktop)
	}
	if string(got.Default["theme"]) != `"dark"` {
		t.Fatalf("默认设置被覆盖：%s", got.Default["theme"])
	}
}

func TestLoadMissingAndCorrupt(t *testing.T) {
	dir := t.TempDir()
	missing := Store{Path: filepath.Join(dir, "missing.json")}
	if got := missing.Load(); got.Desktop.Font != "" || len(got.Default) != 0 {
		t.Fatalf("缺失文件应返回零值：%+v", got)
	}
	corrupt := Store{Path: filepath.Join(dir, "bad.json")}
	if err := os.WriteFile(corrupt.Path, []byte("{"), 0o644); err != nil {
		t.Fatal(err)
	}
	if got := corrupt.Load(); got.Desktop.Font != "" || len(got.Default) != 0 {
		t.Fatalf("损坏文件应返回零值：%+v", got)
	}
}

func TestLoadFallsBackToLegacyPath(t *testing.T) {
	dir := t.TempDir()
	legacy := filepath.Join(dir, "legacy.json")
	if err := (Store{Path: legacy}).Save(Settings{
		Desktop: DesktopSettings{Font: "旧字体"},
	}); err != nil {
		t.Fatal(err)
	}
	store := Store{Path: filepath.Join(dir, "desktop.json"), LegacyPath: legacy}
	if got := store.Load(); got.Desktop.Font != "旧字体" {
		t.Fatalf("旧路径未回退：%+v", got.Desktop)
	}
	if err := store.SaveDesktop(DesktopSettings{Font: "新字体"}); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(store.Path); err != nil {
		t.Fatalf("保存应写入新路径：%v", err)
	}
	if got := store.Load(); got.Desktop.Font != "新字体" {
		t.Fatalf("新路径未生效：%+v", got.Desktop)
	}
}

func TestDefaultUsesSeedDirectory(t *testing.T) {
	store := Default()
	if !strings.HasSuffix(store.Path, filepath.Join(".seed", "desktop.json")) {
		t.Fatalf("默认配置路径 = %q", store.Path)
	}
}
