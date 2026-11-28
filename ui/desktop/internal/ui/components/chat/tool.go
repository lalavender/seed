package chat

import (
	"strings"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/markdown"

	"seed-desktop/internal/domain"
)

// toolBlock 渲染工具调用卡片：运行中自动展开，结束后默认折叠；
// bash 展示命令与输出，edit 展开后展示逐行差异；展开内容底部可收起。
func toolBlock(c *myui.Context, m components.Model, b domain.Block) {
	p := m.Palette
	open, set := m.Current.Expanded[b.ID]
	if !set {
		open = b.Tool == domain.ToolRunning
	}
	bash := strings.EqualFold(b.ToolName, "bash")
	card := components.ContentColumn(c).Background(p.Surface()).Radius(8).
		Border(1, p.Border()).Clip()
	card.Children(func() {
		head := myui.Row(c).Gap(10).AlignItems(myui.Center).Padding(8, 10).
			Label(components.ToolTitle(b.ToolName))
		if head.Hovered() {
			head.Background(p.SurfaceHover())
		}
		head.Children(func() {
			tile := myui.Box(c).Size(22, 22).Radius(5).
				Background(p.Accent().Alpha(0.10)).Center()
			tile.Children(func() {
				myui.Icon(c, components.ToolIcon(b.ToolName)).FontSize(12).TextColor(p.AccentInk())
			})
			myui.Column(c).Grow(1).Gap(1).Children(func() {
				components.Micro(c, components.ToolTitle(b.ToolName), p.Text())
				if b.ToolArgs != "" {
					line := b.ToolArgs
					if bash {
						line = "$ " + line
					}
					components.Mono(c, line, 10, p.Muted()).SingleLine()
				}
			})
			label, color := components.ToolStatus(b.Tool, p)
			components.StatusInline(c, label, color, p)
			icon := components.IconChevronRight
			if open {
				icon = components.IconChevronDown
			}
			myui.Icon(c, icon).FontSize(10).TextColor(p.Muted())
		})
		if head.Clicked() {
			m.Current.Expanded[b.ID] = !open
		}
		hasBody := b.ToolDiff != "" || b.ToolOutput != "" || (bash && b.ToolArgs != "")
		if open && hasBody {
			body := myui.Column(c).BorderWidth(1, 0, 0, 0).
				BorderColor(p.Border()).Padding(10, 12).Gap(6).
				SelectionColor(p.Selection())
			body.Children(func() {
				if bash && b.ToolArgs != "" {
					components.Micro(c, "命令", p.Muted())
					command := b.ToolArgs
					if !strings.HasPrefix(command, "```") {
						command = "```bash\n" + command + "\n```"
					}
					markdown.View(c, command, m.Markdown)
				}
				if b.ToolDiff != "" {
					components.Micro(c, "差异", p.Muted())
					diffView(c, m, b.ToolDiff)
				} else if b.ToolOutput != "" {
					if bash && b.ToolArgs != "" {
						components.Micro(c, "输出", p.Muted())
					}
					toolOutput(c, m, b)
				}
				components.CollapseRow(c, m, b.ID, p)
			})
		}
	})
}

// diffView 按行着色渲染差异：删除红色、新增绿色、上下文使用弱化色。
func diffView(c *myui.Context, m components.Model, diff string) {
	p := m.Palette
	myui.Column(c).FillWidth().Gap(1).Children(func() {
		for _, line := range strings.Split(strings.TrimRight(diff, "\n"), "\n") {
			color := p.Muted()
			switch {
			case strings.HasPrefix(line, "+"):
				color = p.Success()
			case strings.HasPrefix(line, "-"):
				color = p.Danger()
			}
			components.Mono(c, line, 10.5, color).PreserveSpaces()
		}
	})
}

// toolOutput 让短结果保持一行，长结果放进无语言标签的代码块。
func toolOutput(c *myui.Context, m components.Model, b domain.Block) {
	out := strings.TrimSpace(b.ToolOutput)
	if out == "" {
		return
	}
	if !strings.Contains(out, "\n") && len([]rune(out)) <= 120 {
		components.Mono(c, out, 11, m.Palette.Text())
		return
	}
	if !strings.HasPrefix(out, "```") {
		out = "```\n" + out + "\n```"
	}
	markdown.View(c, out, m.Markdown)
}
