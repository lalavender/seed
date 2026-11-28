package sidebar

import (
	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

// Splitter 是侧栏与工作区之间的拖动条：拖动调整宽度，拖到最小宽度收起。
func Splitter(c *myui.Context, m components.Model) {
	handle := myui.Box(c).Width(5).FillHeight().
		Cursor(myui.CursorResizeEW).Center()
	dx, _, pressed := handle.Dragged()
	if pressed && dx != 0 {
		m.Actions.ResizeSidebar(dx)
	}
	if _, _, ended := handle.DragEnded(); ended {
		m.Actions.EndSidebarResize()
	}
	if pressed || handle.Hovered() {
		handle.Children(func() {
			myui.Box(c).Width(2).Height(36).Radius(999).
				Background(m.Palette.Border())
		})
	}
}
