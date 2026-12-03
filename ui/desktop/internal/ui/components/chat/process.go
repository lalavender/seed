package chat

import (
	"fmt"
	"strings"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
)

// processGroup 是一段连续思考与工具调用的折叠组；默认收起，展开后按原有折叠状态显示卡片。
func processGroup(c *myui.Context, m components.Model, row components.TranscriptRow) {
	p := m.Palette
	open := m.Current.Expanded[row.ID]
	summary, running, failed := processSummary(row.Blocks)
	components.ContentColumn(c).Children(func() {
		head := myui.Row(c).FillWidth().Gap(8).AlignItems(myui.Center).
			Padding(6, 8).Radius(6).Label("思考与工具调用")
		if head.Hovered() {
			head.Background(p.SurfaceHover())
		}
		head.Children(func() {
			icon := components.IconChevronRight
			if open {
				icon = components.IconChevronDown
			}
			myui.Icon(c, icon).FontSize(10).TextColor(p.Muted())
			components.Micro(c, "过程", p.Muted())
			myui.Text(c, summary).FontSize(11.5).TextColor(p.Muted()).Grow(1)
			switch {
			case running:
				components.StatusInline(c, "运行中", p.Accent(), p)
			case failed:
				components.StatusInline(c, "有失败", p.Danger(), p)
			}
		})
		if head.Clicked() {
			m.Current.Expanded[row.ID] = !open
		}
		if !open {
			return
		}
		body := myui.Column(c).Gap(30)
		body.Children(func() {
			for _, block := range row.Blocks {
				switch block.Kind {
				case domain.BlockThinking:
					thinkingBlock(c, m, block)
				case domain.BlockTool:
					toolBlock(c, m, block)
				}
			}
		})
	})
}

// processSummary 返回折叠组标题摘要与运行/失败状态。
func processSummary(blocks []domain.Block) (summary string, running, failed bool) {
	thinking, tools := 0, 0
	for _, block := range blocks {
		switch block.Kind {
		case domain.BlockThinking:
			thinking++
		case domain.BlockTool:
			tools++
			switch block.Tool {
			case domain.ToolRunning:
				running = true
			case domain.ToolFailed:
				failed = true
			}
		}
	}
	parts := make([]string, 0, 2)
	if thinking > 0 {
		parts = append(parts, fmt.Sprintf("思考 %d", thinking))
	}
	if tools > 0 {
		parts = append(parts, fmt.Sprintf("工具 %d", tools))
	}
	return strings.Join(parts, " · "), running, failed
}
