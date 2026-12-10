package chat

import (
	"strings"

	myui "github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/markdown"

	"seed-desktop/internal/ui/components"

	"seed-desktop/internal/domain"
)

// userMessage 是右对齐的用户气泡，和正文共用 760px 阅读列；复制入口在气泡左下。
// 技能展开块显示成它原来的 /skill:<名字> 命令，不把 SKILL.md 正文铺进会话。
func userMessage(c *myui.Context, m components.Model, b domain.Block) {
	p := m.Palette
	text, end, doc := userText(m, b)
	components.ContentColumn(c).Children(func() {
		myui.Row(c).FillWidth().Justify(myui.End).Children(func() {
			align := myui.Start
			if len(b.Images) > 0 {
				align = myui.End
			}
			myui.Column(c).AlignItems(align).Gap(4).Children(func() {
				messageImages(c, m, b.Images)
				if strings.TrimSpace(text) != "" {
					userBubble(c, m, text, end, doc)
					components.CopyButton(c, m, text, "复制消息", p)
				}
			})
		})
	})
}

// userText 返回会话页显示的文本、开头命令名结束的符文下标与技能文档路径。
// 技能展开块还原成 /skill:<名字> 加参数；普通消息以 / 开头时触发一次命令加载，
// 加载完的下一帧才能着色与点击。
func userText(m components.Model, b domain.Block) (text string, end int, doc string) {
	if skill, ok := components.ParseSkillMessage(b.Text); ok {
		command := skill.Command()
		text = command
		if skill.Args != "" {
			text += " " + skill.Args
		}
		return text, len([]rune(command)), skill.Path
	}
	if strings.HasPrefix(b.Text, "/") && m.Actions.EnsureCommands != nil {
		m.Actions.EnsureCommands()
	}
	command, end, ok := components.CommandToken(b.Text, m.Current.Commands)
	if !ok {
		return b.Text, 0, ""
	}
	return b.Text, end, components.CommandDoc(command)
}

// userBubble 渲染消息正文：开头命令用命令色，doc 非空时可点击打开技能文档。
func userBubble(c *myui.Context, m components.Model, text string, end int, doc string) {
	p := m.Palette
	if end == 0 {
		bubbleStyle(myui.Text(c, text), p)
		return
	}
	runes := []rune(text)
	bubbleStyle(myui.RichText(c).Children(func() {
		token := myui.Text(c, string(runes[:end])).TextColor(p.Command())
		if doc != "" && m.Actions.OpenPanelFile != nil {
			token.Tooltip("打开技能文档")
			token.OnClick(func() { m.Actions.OpenPanelFile(doc) })
		}
		myui.Text(c, string(runes[end:]))
	}), p)
}

// bubbleStyle 是用户气泡的统一排版，正文与命令着色共用。
func bubbleStyle(e myui.Element, p components.Palette) myui.Element {
	return e.Selectable().FontSize(14.5).LineHeight(1.55).
		Padding(8, 12).Radius(10).MaxWidth(540).
		Background(p.UserBubble()).Border(1, p.UserBorder()).
		SelectionColor(p.Selection())
}

// assistantMessage 用类型标签替代重复头像，正文保持单一阅读列。
func assistantMessage(c *myui.Context, m components.Model, b domain.Block) {
	p := m.Palette
	components.ContentColumn(c).Gap(10).Children(func() {
		myui.Row(c).FillWidth().Gap(8).AlignItems(myui.Center).Children(func() {
			components.Micro(c, "seed", p.AccentInk())
			if label := modelLabel(m); label != "" {
				components.Mono(c, label, 9, p.Muted())
			}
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
		if len(b.Images) > 0 {
			messageImages(c, m, b.Images)
		}
		// 子agent 详情页只读：复制整轮与分叉绑定主会话的块 ID，那里不显示。
		if m.Current.Subagent != nil {
			return
		}
		actions := myui.Row(c).Gap(4).AlignItems(myui.Center).AlignSelf(myui.Start)
		actions.Children(func() {
			components.CopyReplyButton(c, m, b.ID, "复制回答", p)
			branch := components.BranchReplyButton(c, m, b.ID, "分叉会话", p)
			if m.Current.Busy || b.Streaming {
				branch.Disabled(true).Tooltip("生成结束后可分叉")
			}
		})
	})
}

// modelLabel 返回当前模型的展示标签；标签缺失或下标越界时返回空串。
func modelLabel(m components.Model) string {
	if m.Current.ModelIndex < 0 || m.Current.ModelIndex >= len(m.ModelLabels) {
		return ""
	}
	return m.ModelLabels[m.Current.ModelIndex]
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
