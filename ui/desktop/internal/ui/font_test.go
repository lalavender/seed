package ui

import (
	"path/filepath"
	"testing"

	"seed-desktop/internal/config"
	"seed-desktop/internal/fonts"
)

func TestUIFontPersists(t *testing.T) {
	store := config.Store{Path: filepath.Join(t.TempDir(), "settings.json")}
	defaultWorkspace := t.TempDir()
	a := newApp(Options{DefaultWorkspace: defaultWorkspace}, store)
	if a.settings.Font != fonts.UI {
		t.Fatalf("未配置时应使用内置字体：%q", a.settings.Font)
	}
	a.setUIFont("PingFang SC")
	restored := newApp(Options{DefaultWorkspace: defaultWorkspace}, store)
	if restored.settings.Font != "PingFang SC" {
		t.Fatalf("重启后字体未恢复：%q", restored.settings.Font)
	}
}
