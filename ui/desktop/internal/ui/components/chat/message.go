package chat

import (
	myui "github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/markdown"

	"seed-desktop/internal/ui/components"

	"seed-desktop/internal/domain"
)

// userMessage 是右对齐的用户气泡，和正文共用 760px 阅读列；复制入口在气泡左下。
func userMessage(c *myui.Context, m components.Model, b domain.Block) {
	p := m.Palette
	components.ContentColumn(c).Children(func() {
		myui.Row(c).FillWidth().Justify(myui.End).Children(func() {
			myui.Column(c).AlignItems(myui.Start).Gap(2).Children(func() {
				myui.Text(c, b.Text).Selectable().FontSize(14.5).LineHeight(1.55).
					Padding(8, 12).Radius(10).MaxWidth(540).
					Background(p.UserBubble()).Border(1, p.UserBorder()).
					SelectionColor(p.Selection())
				components.CopyButton(c, m, b.Text, "复制消息", p)
			})
		})
	})
}

// assistantMessage 用类型标签替代重复头像，正文保持单一阅读列。
func assistantMessage(c *myui.Context, m components.Model, b domain.Block) {
	p := m.Palette
	components.ContentColumn(c).Gap(10).Children(func() {
		myui.Row(c).FillWidth().Gap(8).AlignItems(myui.Center).Children(func() {
			components.Micro(c, "seed", p.AccentInk())
			components.Mono(c, m.ModelLabels[m.Current.ModelIndex], 9, p.Muted())
			if b.Streaming {
				components.StatusInline(c, "streaming", p.Accent(), p)
			}
		})
		body := myui.Column(c).SelectionColor(p.Selection())
		body.Children(func() {
			if b.Streaming {
				markdown.Stream(c, b.Text, m.Markdown)
			} else {
				markdown.View(c, b.Text, m.Markdown)
			}
		})
		components.CopyReplyButton(c, m, b.ID, "复制回答", p).AlignSelf(myui.Start)
	})
}

// noticeMessage 是居中的低强调系统提示。
func noticeMessage(c *myui.Context, b domain.Block, p components.Palette) {
	components.ContentColumn(c).Children(func() {
		myui.Row(c).FillWidth().Justify(myui.Center).Children(func() {
			myui.Text(c, b.Text).FontSize(10).LetterSpacing(0.4).
				TextColor(p.Muted())
		})
	})
}

// errorMessage 是居中的错误提示。
func errorMessage(c *myui.Context, b domain.Block, p components.Palette) {
	components.ContentColumn(c).Children(func() {
		myui.Row(c).FillWidth().Justify(myui.Center).Children(func() {
			myui.Text(c, b.Text).FontSize(10.5).LetterSpacing(0.2).
				TextColor(p.Danger())
		})
	})
}
