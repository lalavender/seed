package chat

import (
	"math"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

// railPad 是刻度组与栏顶、栏底之间的最小留白。
const railPad float32 = 12

// tickPitchDefault 是相邻刻度中心的默认间距。
const tickPitchDefault float32 = 8

// tickHitRadius 是点击命中刻度的最大垂直距离。
const tickHitRadius float32 = 8

// MessageRail 在转录左缘绘制用户消息刻度：刻度组在栏内垂直居中，
// 当前可见轮次高亮加长，悬停增亮，点击跳到该条消息。
func MessageRail(c *myui.Context, m components.Model) {
	rail := m.Current.Rail
	turns := m.Current.Turns
	if rail == nil || len(turns) == 0 {
		return
	}
	p := m.Palette
	rail.Hover = -1
	bar := myui.ButtonBase(c).Width(26).FillHeight().
		Margin(0, 0, 0, 2).Label("消息定位").Tooltip("消息定位").
		Cursor(myui.CursorPointer)
	if _, y, ok := bar.PointerPosition(); ok && rail.Height > 0 {
		rail.Hover = nearestTurn(len(turns), y, rail.Height)
	}
	if bar.Clicked() {
		if _, y, ok := bar.PointerPosition(); ok {
			if i := nearestTurn(len(turns), y, rail.Height); i >= 0 {
				m.Actions.JumpBlock(turns[i].ID)
			}
		}
	}
	active := activeTurn(turns, m.Current.List)
	bar.Draw(func(painter *myui.Painter, r myui.Rect) {
		rail.Height = r.H
		pitch := tickPitch(len(turns), r.H)
		for i := range turns {
			width := float32(12)
			color := p.Muted().Alpha(0.45)
			switch {
			case i == active:
				width, color = 20, p.Text()
			case i == rail.Hover:
				width, color = 16, p.AccentInk()
			}
			x := r.X + 4
			y := r.Y + tickY(i, len(turns), pitch, r.H)
			painter.Fill(myui.Rect{X: x, Y: y - 1.5, W: width, H: 3}, color, 1.5)
		}
	})
}

// tickPitch 返回相邻刻度的中心间距：默认 8px，刻度放不下时压缩，
// 保证整组刻度留在栏内。
func tickPitch(count int, height float32) float32 {
	if count <= 1 {
		return 0
	}
	room := height - 2*railPad - 3
	if room <= 0 {
		return 0
	}
	if limit := room / float32(count-1); limit < tickPitchDefault {
		return limit
	}
	return tickPitchDefault
}

// tickY 返回第 i 个刻度的纵向中心；整组刻度在栏内垂直居中。
func tickY(i, count int, pitch, height float32) float32 {
	group := float32(count-1)*pitch + 3
	return (height-group)/2 + 1.5 + float32(i)*pitch
}

// nearestTurn 返回距纵坐标最近的刻度下标；超出命中半径时返回 -1。
func nearestTurn(count int, y, height float32) int {
	if count == 0 {
		return -1
	}
	pitch := tickPitch(count, height)
	best, bestDist := 0, float32(math.MaxFloat32)
	for i := 0; i < count; i++ {
		if d := float32(math.Abs(float64(y - tickY(i, count, pitch, height)))); d < bestDist {
			best, bestDist = i, d
		}
	}
	if bestDist > tickHitRadius {
		return -1
	}
	return best
}

// activeTurn 返回首条可见行对应的轮次；没有可见行时取第一轮。
func activeTurn(turns []components.Turn, list *myui.ListState) int {
	if list == nil {
		return -1
	}
	first, _ := list.Visible()
	active := 0
	for i, turn := range turns {
		if turn.Row > first {
			break
		}
		active = i
	}
	return active
}
