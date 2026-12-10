package ui

import (
	"path/filepath"
	"testing"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/config"
	"seed-desktop/internal/ui/settings"
)

// 关于页在开发构建中也显示 mygo.json 的版本号。
func TestAboutPageShowsAppVersion(t *testing.T) {
	a := newApp(Options{DefaultWorkspace: t.TempDir()}, config.Store{
		Path: filepath.Join(t.TempDir(), "desktop.json"),
	})
	if a.version == "" {
		t.Fatal("未解析到版本号")
	}
	a.settings = settings.State{Open: true, Category: 2, Font: "system-ui"}
	tt := myui.NewTester(a.layout, 1180, 900)
	if !tt.HasText("v" + a.version) {
		t.Fatalf("关于页缺少版本 %q：%v", "v"+a.version, tt.Texts())
	}
}
