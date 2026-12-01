package ui

import (
	"testing"

	"seed-desktop/internal/domain"

	myui "github.com/egoist/mygo/ui"
)

// TestDrainNotices 验证扩展通知在布局时转为 Toast 并清空队列。
func TestDrainNotices(t *testing.T) {
	a, c := newPanelTestApp(t, t.TempDir())
	c.state.Notifications = []domain.ExtensionNotice{
		{Text: "目标已阻塞：同一个阻塞连续 3 轮", Type: "warning"},
	}
	var tt *myui.Tester
	tt = myui.NewTester(func(ctx *myui.Context) {
		a.drainNotices(ctx, c)
	}, 600, 400)
	tt.Frame()
	if len(c.state.Notifications) != 0 {
		t.Fatalf("通知队列应被清空：%+v", c.state.Notifications)
	}
	if !tt.HasText("目标已阻塞") {
		t.Fatalf("通知应呈现为 Toast：%v", tt.Texts())
	}
}
