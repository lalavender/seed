package chat

import (
	"strings"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/markdown"

	"seed-desktop/internal/domain"
)

// thinkingPreviewWidth 是折叠摘要的固定宽度；摘要字体较小，因此接近阅读列上限。
const thinkingPreviewWidth float32 = 660

// thinkingBlock 渲染可展开的思考过程；默认折叠为一行摘要。
func thinkingBlock(c *myui.Context, m components.Model, b domain.Block) {
	p := m.Palette
	open := m.Current.Expanded[b.ID]
	components.ContentColumn(c).Gap(2).Children(func() {
		head := myui.Row(c).Gap(8).AlignItems(myui.Center).Padding(4, 6).
			Radius(4).FillWidth().Label("思考")
		if head.Hovered() {
			head.Background(p.SurfaceHover())
		}
		head.Children(func() {
			components.Micro(c, "thinking", p.Muted())
			if !open {
				if line := thinkingPreview(b.Text); line != "" {
					myui.Text(c, line).FontSize(10.5).TextColor(p.Muted()).
						SingleLine().MaxWidth(thinkingPreviewWidth).Opacity(0.8)
				}
			}
			myui.Spacer(c)
			icon := components.IconChevronRight
			if open {
				icon = components.IconChevronDown
			}
			myui.Icon(c, icon).FontSize(10).TextColor(p.Muted())
		})
		if head.Clicked() {
			m.Current.Expanded[b.ID] = !open
		}
		if open {
			body := myui.Column(c).Padding(4, 12, 4, 12).
				BorderWidth(0, 0, 0, 1).BorderColor(p.Border()).
				SelectionColor(p.Selection())
			body.Children(func() {
				if b.Streaming {
					markdown.Stream(c, b.Text, m.Markdown)
				} else {
					markdown.View(c, b.Text, m.Markdown)
				}
				components.CollapseRow(c, m, b.ID, p)
			})
		}
	})
}

// thinkingPreview 取思考文本开头作为折叠摘要：换行折为空格，超长截断。
func thinkingPreview(text string) string {
	line := strings.TrimLeft(strings.Join(strings.Fields(text), " "), "# ")
	runes := []rune(line)
	if len(runes) > 160 {
		return string(runes[:160]) + "…"
	}
	return line
}
