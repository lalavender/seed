package ui

import (
	"testing"

	panelui "seed-desktop/internal/ui/components/panel"

	"seed-desktop/internal/config"
)

// newPanelTestApp 建立带临时工作区的应用与草稿会话。
func newPanelTestApp(t *testing.T, workspace string) (*app, *chat) {
	t.Helper()
	store := config.Store{Path: t.TempDir() + "/settings.json"}
	a := newApp(Options{Workspace: workspace}, store)
	return a, a.pending
}

// TestResizePanel 验证拖动宽度、范围夹紧与配置持久化；细节逻辑见 panel 包测试。
func TestResizePanel(t *testing.T) {
	store := config.Store{Path: t.TempDir() + "/settings.json"}
	a := newApp(Options{Workspace: t.TempDir()}, store)
	c := a.pending
	if a.panelWidth != panelui.DefaultWidth {
		t.Fatalf("默认宽度 = %v，期望 %v", a.panelWidth, panelui.DefaultWidth)
	}
	// 面板关闭时忽略拖动。
	panelui.Resize(&a.panelWidth, &c.panel, 50, a)
	if a.panelWidth != panelui.DefaultWidth {
		t.Fatalf("关闭状态不应改变宽度：%v", a.panelWidth)
	}
	panelui.Toggle(&c.panel, a)
	panelui.Resize(&a.panelWidth, &c.panel, 60, a)
	if a.panelWidth != panelui.DefaultWidth+60 {
		t.Fatalf("拖动增量未生效：%v", a.panelWidth)
	}
	panelui.Resize(&a.panelWidth, &c.panel, 1000, a)
	if a.panelWidth != panelui.MaxWidth {
		t.Fatalf("应夹在上限：%v", a.panelWidth)
	}
	panelui.Resize(&a.panelWidth, &c.panel, -1000, a)
	if a.panelWidth != panelui.MinWidth {
		t.Fatalf("应夹在下限：%v", a.panelWidth)
	}
	a.saveConfig()
	if got := store.Load().Desktop.PanelWidth; got != panelui.MinWidth {
		t.Fatalf("持久化宽度 = %v，期望 %v", got, panelui.MinWidth)
	}
	restored := newApp(Options{Workspace: t.TempDir()}, store)
	if restored.panelWidth != panelui.MinWidth {
		t.Fatalf("重启后宽度 = %v，期望 %v", restored.panelWidth, panelui.MinWidth)
	}
	// 越界配置在加载时夹紧。
	if err := store.SaveDesktop(config.DesktopSettings{PanelWidth: 9999}); err != nil {
		t.Fatal(err)
	}
	if clamped := newApp(Options{Workspace: t.TempDir()}, store); clamped.panelWidth != panelui.MaxWidth {
		t.Fatalf("越界宽度应夹到上限：%v", clamped.panelWidth)
	}
}

func TestCloseTerminalNil(t *testing.T) {
	a, c := newPanelTestApp(t, t.TempDir())
	c.panel.CloseTerminal()
	a.dropPending()
}
