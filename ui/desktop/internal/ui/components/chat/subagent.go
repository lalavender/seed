package chat

import (
	"seed-desktop/internal/domain"
	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

// SubagentPage 渲染子agent 详情页：顶部返回、描述、状态与错误，正文复用主会话转录。
func SubagentPage(c *myui.Context, m components.Model) {
	sub := m.Current.Subagent
	if sub == nil {
		return
	}
	p := m.Palette
	myui.Column(c).Grow(1).FillHeight().Children(func() {
		subagentPageHeader(c, m, sub)
		switch {
		case sub.Loading:
			subagentPlaceholder(c, "正在加载子agent记录…", p.Muted())
		case len(sub.Blocks) == 0 && sub.Error != "":
			subagentPlaceholder(c, "子agent 记录加载失败", p.Danger())
		case len(sub.Blocks) == 0:
			subagentPlaceholder(c, subagentEmptyText(sub.Status), p.Muted())
		default:
			TranscriptList(c, subagentTranscriptModel(m, sub))
		}
	})
}

// subagentTranscriptModel 用子agent 自己的转录块、列表与展开状态构造子视图 Model：
// 正文渲染与主会话完全一致，但宿主动作不能作用于父会话。
func subagentTranscriptModel(m components.Model, sub *components.SubagentView) components.Model {
	// 防御性初始化：正常投影总是带上每子agent 的 List 与 Expanded，
	// 这里保证直接构造视图时也不会因 nil map / nil 列表而崩溃。
	if sub.List == nil {
		sub.List = &myui.ListState{}
	}
	if sub.Expanded == nil {
		sub.Expanded = map[string]bool{}
	}
	m.Current.Rows = components.TranscriptRows(sub.Blocks)
	m.Current.List = sub.List
	m.Current.Expanded = sub.Expanded
	// 子会话跑在自己的模型上：有模型信息时只显示它；没有时沿用父会话的标签与下标。
	if sub.ModelLabel != "" {
		m.ModelLabels = []string{sub.ModelLabel}
		m.Current.ModelIndex = 0
	}
	// Busy 由信封状态表达，不用父会话的生成状态。
	m.Current.Busy = sub.Status == domain.SubagentRunning
	// 整轮复制与分叉都绑定主会话的块 ID，详情页里置空（按钮也不渲染）。
	m.Actions.CopyReply = nil
	m.Actions.ForkReply = nil
	return m
}

// subagentPageHeader 是详情页顶部：返回按钮、描述、状态、子agent ID 与错误文本。
func subagentPageHeader(c *myui.Context, m components.Model, sub *components.SubagentView) {
	p := m.Palette
	myui.Row(c).FillWidth().Padding(10, 18).Gap(10).
		AlignItems(myui.Center).BorderWidth(0, 0, 1, 0).
		BorderColor(p.Border()).Children(func() {
		back := myui.ButtonBase(c).Padding(6, 8).Radius(6).Label("返回")
		if back.Hovered() {
			back.Background(p.RowHover())
		}
		back.Children(func() {
			myui.Row(c).Gap(6).AlignItems(myui.Center).Children(func() {
				myui.Icon(c, components.IconBack).FontSize(13).TextColor(p.Muted())
				myui.Text(c, "返回").FontSize(13)
			})
		})
		back.OnClick(m.Actions.CloseSubagent)
		myui.Column(c).Grow(1).Gap(2).Children(func() {
			myui.Text(c, subagentTitle(sub)).FontSize(15).FontWeight(600).
				TextColor(p.Text()).SingleLine()
			myui.Row(c).Gap(10).AlignItems(myui.Center).Children(func() {
				components.StatusInline(c, subagentStatusText(sub.Status),
					subagentStatusColor(sub.Status, p), p)
				components.Mono(c, sub.ID, 9, p.Muted())
			})
			if sub.Error != "" {
				myui.Text(c, sub.Error).FontSize(10.5).TextColor(p.Danger())
			}
		})
	})
}

// subagentPlaceholder 是详情页正文的占位：加载中、加载失败或没有输出。
func subagentPlaceholder(c *myui.Context, text string, color myui.Color) {
	myui.Column(c).Grow(1).FillWidth().Justify(myui.Center).
		AlignItems(myui.Center).Children(func() {
		myui.Text(c, text).FontSize(11.5).TextColor(color)
	})
}

// subagentEmptyText 是没有转录时给用户的说明：已结束说明确实没有输出。
func subagentEmptyText(status domain.SubagentStatus) string {
	if status == domain.SubagentCompleted || status == domain.SubagentFailed {
		return "子agent 没有输出"
	}
	return "等待子agent输出…"
}

// subagentTitle 返回详情页标题；没有描述时退回通用名称。
func subagentTitle(sub *components.SubagentView) string {
	if sub.Description != "" {
		return sub.Description
	}
	return "子agent"
}

// subagentStatusText 返回子agent 状态的中文标签。
func subagentStatusText(status domain.SubagentStatus) string {
	switch status {
	case domain.SubagentCompleted:
		return "已完成"
	case domain.SubagentFailed:
		return "失败"
	default:
		return "运行中"
	}
}

// subagentStatusColor 返回状态对应的颜色：完成绿色、失败错误色、运行中强调墨色。
func subagentStatusColor(status domain.SubagentStatus, p components.Palette) myui.Color {
	switch status {
	case domain.SubagentCompleted:
		return p.Success()
	case domain.SubagentFailed:
		return p.Danger()
	default:
		return p.AccentInk()
	}
}
