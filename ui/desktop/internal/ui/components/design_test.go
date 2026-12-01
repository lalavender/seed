package components

import (
	"testing"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
)

func TestIconsParse(t *testing.T) {
	icons := map[string]any{
		"sprout":        IconSprout,
		"plus":          IconPlus,
		"chevron down":  IconChevronDown,
		"chevron right": IconChevronRight,
		"folder":        IconFolder,
		"plugins":       IconPlugins,
		"settings":      IconSettings,
		"terminal":      IconTerminal,
		"file":          IconFile,
		"pencil":        IconPencil,
		"copy":          IconCopy,
		"search":        IconSearch,
		"send":          IconSend,
		"stop":          IconStop,
		"branch":        IconBranch,
		"sun":           IconSun,
		"moon":          IconMoon,
		"monitor":       IconMonitor,
		"theme auto":    IconThemeAuto,
		"paperclip":     IconPaperclip,
		"image":         IconImage,
		"approval":      IconApproval,
		"model":         IconModel,
		"sidebar close": IconSidebarCollapse,
		"sidebar open":  IconSidebarExpand,
		"trash":         IconTrash,
		"refresh":       IconRefresh,
	}
	for name, icon := range icons {
		if icon == nil {
			t.Fatalf("图标 %s 未解析", name)
		}
	}
}

func TestToolTitle(t *testing.T) {
	tests := map[string]string{
		"bash":       "Bash",
		"read":       "Read",
		"web_search": "Web Search",
		"":           "工具",
	}
	for input, want := range tests {
		if got := ToolTitle(input); got != want {
			t.Fatalf("ToolTitle(%q) = %q，期望 %q", input, got, want)
		}
	}
}

func TestWorkspaceLabel(t *testing.T) {
	cases := []struct {
		in   string
		want string
	}{
		{"~/Documents/my-pi", "my-pi"},
		{"~/Documents/my-pi/", "my-pi"},
		{"", "工作区"},
	}
	for _, c := range cases {
		if got := workspaceLabel(c.in); got != c.want {
			t.Fatalf("workspaceLabel(%q) = %q，期望 %q", c.in, got, c.want)
		}
	}
}

func TestPaletteThemes(t *testing.T) {
	light := NewPalette(myui.LightTheme())
	dark := NewPalette(myui.DarkTheme())
	if light.dark || !dark.dark {
		t.Fatalf("主题标记错误：light=%v dark=%v", light.dark, dark.dark)
	}
	if light.bg == dark.bg {
		t.Fatal("明暗主题背景不应相同")
	}
}

func TestToolStatus(t *testing.T) {
	p := NewPalette(myui.LightTheme())
	for _, state := range []domain.ToolState{
		domain.ToolRunning,
		domain.ToolCompleted,
		domain.ToolFailed,
		domain.ToolCancelled,
	} {
		if label, _ := ToolStatus(state, p); label == "" {
			t.Fatalf("状态 %q 没有标签", state)
		}
	}
}
