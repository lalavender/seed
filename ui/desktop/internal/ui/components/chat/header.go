package chat

import (
	"strings"

	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

// Header 渲染会话标题、目标徽标、右侧面板开关与新建会话按钮。
func Header(c *myui.Context, m components.Model) {
	myui.Row(c).Padding(10, 24).Gap(2).AlignItems(myui.Center).
		BorderWidth(0, 0, 1, 0).BorderColor(m.Palette.Border()).Children(func() {
		myui.Text(c, m.Current.Title).FontSize(16).FontWeight(600).
			Grow(1).SingleLine()
		if m.Current.Goal != "" {
			goalButton(c, m)
		}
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

// goalButton 是目标状态徽标：颜色区分进行中/暂停/阻塞/完成；
// 菜单命令全部来自 seed 上报的命令发现结果，UI 不内置命令名。
func goalButton(c *myui.Context, m components.Model) {
	p := m.Palette
	label, color := goalStateLabel(m.Current.Goal, p)
	chip := myui.ButtonBase(c).Padding(4, 8).Radius(6).Center().
		Label("目标").Tooltip(m.Current.Goal)
	if chip.Hovered() {
		chip.Background(p.SurfaceHover())
	}
	chip.Children(func() {
		components.Micro(c, label, color)
	})
	commands := goalCommands(m.Current.Commands)
	chip.Menu(func(menu *myui.Menu) {
		if len(commands) == 0 {
			menu.Item("目标命令未加载").Disabled(true)
			return
		}
		for _, command := range commands {
			if menu.Item(goalCommandLabel(command)).Chosen() {
				m.Actions.RunGoalCommand("/" + command.Name)
			}
		}
	})
}

// goalCommands 从命令发现结果中挑出目标扩展命令。
func goalCommands(commands []session.Command) []session.Command {
	out := make([]session.Command, 0, 4)
	for _, command := range commands {
		if command.Source == "extension" &&
			strings.HasPrefix(strings.ToLower(command.Name), "goal-") {
			out = append(out, command)
		}
	}
	return out
}

// goalCommandLabel 用扩展提供的描述作为菜单文案，缺省退回命令名。
func goalCommandLabel(command session.Command) string {
	if command.Description != "" {
		return command.Description
	}
	return command.Name
}

// goalStateLabel 把扩展上报的 goal 状态文本映射为徽标文案与颜色。
func goalStateLabel(status string, p components.Palette) (string, myui.Color) {
	switch {
	case strings.HasPrefix(status, "Goal complete"):
		return "目标 · 已完成", p.Success()
	case strings.HasPrefix(status, "Goal blocked"):
		return "目标 · 已阻塞", p.Danger()
	case strings.HasPrefix(status, "Goal paused"):
		return "目标 · 已暂停", p.Warning()
	default:
		return "目标 · 进行中", p.AccentInk()
	}
}
