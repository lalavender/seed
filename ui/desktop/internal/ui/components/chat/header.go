package chat

import (
	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

// Header 渲染会话标题、右侧面板开关与新建会话按钮。
func Header(c *myui.Context, m components.Model) {
	myui.Row(c).Padding(10, 24).Gap(2).AlignItems(myui.Center).
		BorderWidth(0, 0, 1, 0).BorderColor(m.Palette.Border()).Children(func() {
		myui.Text(c, m.Current.Title).FontSize(16).FontWeight(600).
			Grow(1).SingleLine()
		if m.Current.Latest {
			latest := components.IconButton(c, m.Palette, components.IconChevronDown, "回到最新", 26)
			latest.KeyShortcuts(myui.Cmd, myui.KeyEnd)
			if latest.Clicked() {
				m.Actions.JumpLatest()
			}
		}
		panel := components.IconButton(c, m.Palette, components.IconPanelRight, "右侧面板", 26)
		if m.Current.Panel != nil {
			panel.Background(m.Palette.Selection())
		}
		if panel.Clicked() {
			m.Actions.TogglePanel()
		}
		plus := components.IconButton(c, m.Palette, components.IconPlus, "新建会话", 26)
		if plus.Clicked() {
			m.Actions.NewSession()
		}
	})
}
