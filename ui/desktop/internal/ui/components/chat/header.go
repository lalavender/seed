package chat

import (
	"strconv"
	"strings"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

// Header 渲染会话标题、居中的归档/删除、子agent 与目标徽标、右侧面板开关。
func Header(c *myui.Context, m components.Model) {
	myui.Grid(c).FillWidth().Padding(10, 24).Gap(8).AlignItems(myui.Center).
		ColumnTracks(myui.Fr(1), myui.FitContent(), myui.Fr(1)).
		BorderWidth(0, 0, 1, 0).BorderColor(m.Palette.Border()).Children(func() {
		myui.Text(c, m.Current.Title).FontSize(16).FontWeight(600).SingleLine()
		sessionActions(c, m)
		myui.Row(c).FillWidth().Gap(2).AlignItems(myui.Center).Justify(myui.End).Children(func() {
			subagentButton(c, m)
			if m.Current.Goal != "" {
				goalButton(c, m)
			}
			panel := components.IconButton(c, m.Palette, components.IconPanelRight, "右侧面板", 26)
			if m.Current.Panel != nil {
				panel.Background(m.Palette.Selection())
			}
			if panel.Clicked() {
				m.Actions.TogglePanel()
			}
		})
	})
}

// sessionActions 是标题栏中央的归档与删除操作；直接复用侧边栏的动作。
func sessionActions(c *myui.Context, m components.Model) {
	row := myui.Row(c).Gap(6).AlignItems(myui.Center)
	if !m.Current.Manageable || m.Actions.ToggleSessionArchive == nil || m.Actions.DeleteSession == nil {
		return
	}
	row.Children(func() {
		archiveLabel := "归档"
		if m.Current.Archived {
			archiveLabel = "取消归档"
		}
		archive := headerAction(c, m, archiveLabel, false)
		archive.OnClick(func() {
			m.Actions.ToggleSessionArchive(m.Current.ID)
		})
		remove := headerAction(c, m, "删除", true)
		remove.OnClick(func() {
			m.Actions.DeleteSession(m.Current.ID)
		})
	})
}

// headerAction 是标题栏里的轻量操作按钮。
func headerAction(c *myui.Context, m components.Model, label string, danger bool) myui.Element {
	p := m.Palette
	btn := myui.ButtonBase(c).Padding(4, 10).Radius(7).Label(label).
		Background(p.Surface()).Border(1, p.Border())
	if btn.Hovered() {
		btn.Background(p.RowHover())
	}
	btn.Children(func() {
		color := p.Text()
		if danger {
			color = p.Danger()
		}
		myui.Text(c, label).FontSize(11.5).TextColor(color)
	})
	return btn
}

// subagentButton 是子agent 徽标：一个时直接打开，多个时弹出菜单选择。
func subagentButton(c *myui.Context, m components.Model) {
	subs := m.Current.Subagents
	if len(subs) == 0 {
		return
	}
	p := m.Palette
	chip := myui.ButtonBase(c).Padding(4, 8).Radius(6).Center().
		Label("子agent").Tooltip("查看子agent详情")
	if chip.Hovered() {
		chip.Background(p.SurfaceHover())
	}
	chip.Children(func() {
		// 描述来自扩展，限制宽度避免长文案挤掉右侧按钮。
		myui.Text(c, subagentBadgeText(subs)).FontSize(11).FontWeight(600).
			SingleLine().MaxWidth(280).TextColor(subagentBadgeColor(subs, p))
	})
	if len(subs) == 1 {
		if chip.Clicked() {
			m.Actions.OpenSubagent(subs[0].ID)
		}
		return
	}
	chip.Menu(func(menu *myui.Menu) {
		for _, sub := range subagentMenuOrder(subs) {
			if menu.Item(subagentMenuLabel(sub)).Chosen() {
				m.Actions.OpenSubagent(sub.ID)
			}
		}
	})
}

// subagentBadgeText 组合徽标文案：单个显示描述与结束状态，多个显示数量。
func subagentBadgeText(subs []components.SubagentView) string {
	if len(subs) > 1 {
		return "子agent · " + strconv.Itoa(len(subs))
	}
	text := "子agent"
	if subs[0].Description != "" {
		text += " · " + subs[0].Description
	}
	if suffix := subagentStatusSuffix(subs[0].Status); suffix != "" {
		text += " · " + suffix
	}
	return text
}

// subagentBadgeColor 反映整批子agent 的总体状态：仍在运行取强调色，
// 全部结束时有失败取错误色，否则取绿色。
func subagentBadgeColor(subs []components.SubagentView, p components.Palette) myui.Color {
	failed := false
	for _, sub := range subs {
		if sub.Status == domain.SubagentRunning {
			return p.AccentInk()
		}
		if sub.Status == domain.SubagentFailed {
			failed = true
		}
	}
	if failed {
		return p.Danger()
	}
	return p.Success()
}

// subagentMenuOrder 把运行中的子agent 排到前面，其余保持创建顺序。
func subagentMenuOrder(subs []components.SubagentView) []components.SubagentView {
	ordered := make([]components.SubagentView, 0, len(subs))
	for _, sub := range subs {
		if sub.Status == domain.SubagentRunning {
			ordered = append(ordered, sub)
		}
	}
	for _, sub := range subs {
		if sub.Status != domain.SubagentRunning {
			ordered = append(ordered, sub)
		}
	}
	return ordered
}

// subagentMenuLabel 是菜单项文案：描述（缺省为通用名称）加状态。
func subagentMenuLabel(sub components.SubagentView) string {
	description := sub.Description
	if description == "" {
		description = "子agent"
	}
	return description + " · " + subagentStatusText(sub.Status)
}

// subagentStatusSuffix 返回徽标上的状态后缀；运行中不加后缀。
func subagentStatusSuffix(status domain.SubagentStatus) string {
	if status == domain.SubagentCompleted || status == domain.SubagentFailed {
		return subagentStatusText(status)
	}
	return ""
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
