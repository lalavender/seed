package chat

import (
	"testing"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

func TestMessageRailJump(t *testing.T) {
	var list myui.ListState
	rail := components.RailState{}
	jumped := ""
	m := components.Model{
		Palette: components.NewPalette(myui.DarkTheme()),
		Current: components.SessionView{
			Turns: []components.Turn{
				{ID: "b1", Row: 0},
				{ID: "b4", Row: 5},
			},
			Rail: &rail,
			List: &list,
		},
		Actions: components.Actions{
			JumpBlock: func(id string) { jumped = id },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		myui.Row(c).Fill().Children(func() {
			MessageRail(c, m)
			myui.Spacer(c)
		})
	}, 300, 500)
	tt.SetDark(true)
	tt.Frame()

	rect, ok := tt.Find("消息定位")
	if !ok {
		t.Fatalf("找不到刻度栏：%v", tt.Texts())
	}
	if rect.X > 10 || rect.W != 26 || rect.H != 500 {
		t.Fatalf("刻度栏应在左缘并撑满高度：%+v", rect)
	}
	// 两个刻度成组垂直居中：第 i 条中心 = (H-组高)/2 + 1.5 + i*8。
	group := tickPitchDefault + 3
	tickY := func(i float32) float32 {
		return (rect.H-group)/2 + 1.5 + i*tickPitchDefault
	}
	if got := tickY(0); got < 200 || got > 300 {
		t.Fatalf("刻度组应垂直居中，中心位置 = %v", got)
	}
	img := tt.Image()
	if r := img.RGBAAt(int(rect.X)+10, int(rect.Y+tickY(0))).R; r < 180 {
		t.Fatalf("当前轮次刻度应高亮，R = %d", r)
	}
	if r := img.RGBAAt(int(rect.X)+10, int(rect.Y+tickY(1))).R; r > 140 {
		t.Fatalf("非当前轮次刻度应弱化，R = %d", r)
	}

	tt.ClickAt(rect.X+14, rect.Y+tickY(0))
	if jumped != "b1" {
		t.Fatalf("点击第一轮跳转 = %q，期望 b1", jumped)
	}
	tt.ClickAt(rect.X+14, rect.Y+tickY(1))
	if jumped != "b4" {
		t.Fatalf("点击第二轮跳转 = %q，期望 b4", jumped)
	}
	jumped = ""
	tt.ClickAt(rect.X+14, rect.Y+40)
	if jumped != "" {
		t.Fatalf("点击刻度之外不应跳转，得到 %q", jumped)
	}
}

func TestTickPitchCompression(t *testing.T) {
	if got := tickPitch(0, 500); got != 0 {
		t.Fatalf("无刻度时间距 = %v，期望 0", got)
	}
	if got := tickPitch(1, 500); got != 0 {
		t.Fatalf("单刻度间距 = %v，期望 0", got)
	}
	if got := tickPitch(2, 500); got != tickPitchDefault {
		t.Fatalf("少量刻度应使用默认间距，得到 %v", got)
	}
	// 200 条刻度必须压缩到栏内：整组刻度保持在上下 railPad 之间。
	count := 200
	pitch := tickPitch(count, 500)
	first := tickY(0, count, pitch, 500) - 1.5
	last := tickY(count-1, count, pitch, 500) + 1.5
	if first < railPad || last > 500-railPad {
		t.Fatalf("压缩后刻度组超出栏：%v..%v", first, last)
	}
}
