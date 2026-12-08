package components

import (
	"strings"

	myui "github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/markdown"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/fonts"
)

// contentWidth 是转录与输入区的阅读列宽度，所有消息类型共用同一条网格。
const contentWidth float32 = 760

// ContentColumn 创建一个居中的定宽内容列。
func ContentColumn(c *myui.Context) myui.Element {
	return myui.Column(c).MaxWidth(contentWidth).FillWidth().AlignSelf(myui.Center)
}

// Palette 是双主题：浅色取自 Coolors 的奶油/鼠尾草/沙色/驼色，
// 深色取自 8 级灰阶（#131316 到 #6A6B70），并用派生近白作强调色。
type Palette struct {
	dark         bool
	bg           myui.Color
	frame        myui.Color
	sidebar      myui.Color
	surface      myui.Color
	surfaceHover myui.Color
	border       myui.Color
	text         myui.Color
	muted        myui.Color
	accent       myui.Color
	accentHover  myui.Color
	accentText   myui.Color
	accentInk    myui.Color
	link         myui.Color
	rowHover     myui.Color
	selection    myui.Color
	userBubble   myui.Color
	userBorder   myui.Color
	command      myui.Color
	codeBg       myui.Color
	shadow       myui.Color
	success      myui.Color
	warning      myui.Color
	danger       myui.Color
}

func NewPalette(t *myui.Theme) Palette {
	if t.Dark {
		return Palette{
			dark:         true,
			bg:           myui.Hex("#131316"),
			frame:        myui.Hex("#0E0E11"),
			sidebar:      myui.Hex("#1C1C21"),
			surface:      myui.Hex("#26262C"),
			surfaceHover: myui.Hex("#2F3037"),
			border:       myui.Hex("#393A41"),
			text:         myui.Hex("#E8E8EB"),
			muted:        myui.Hex("#9C9DA3"),
			accent:       myui.Hex("#E8E8EB"),
			accentHover:  myui.Hex("#FFFFFF"),
			accentText:   myui.Hex("#131316"),
			accentInk:    myui.Hex("#C9CAD0"),
			link:         myui.Hex("#C9CAD0"),
			rowHover:     myui.Hex("#2F3037"),
			selection:    myui.Hex("#393A41"),
			userBubble:   myui.Hex("#2F3037"),
			userBorder:   myui.Hex("#4B4C52"),
			command:      myui.Hex("#8FA9E4"),
			codeBg:       myui.Hex("#1C1C21"),
			shadow:       myui.RGBA(0, 0, 0, 0.45),
			success:      myui.Hex("#8FCB9B"),
			warning:      myui.Hex("#E3C07A"),
			danger:       myui.Hex("#E59A9A"),
		}
	}
	return Palette{
		bg:           myui.Hex("#FEFAE0"),
		frame:        myui.Hex("#DDE4BE"),
		sidebar:      myui.Hex("#E9EDC9"),
		surface:      myui.Hex("#FAEDCD"),
		surfaceHover: myui.Hex("#F3E4C3"),
		border:       myui.Hex("#D4A373").Alpha(0.45),
		text:         myui.Hex("#2F3324"),
		muted:        myui.Hex("#5F6452"),
		accent:       myui.Hex("#D4A373"),
		accentHover:  myui.Hex("#C49363"),
		accentText:   myui.Hex("#241A10"),
		accentInk:    myui.Hex("#7A5B40"),
		link:         myui.Hex("#7A5B40"),
		rowHover:     myui.Hex("#DDE4BE"),
		selection:    myui.Hex("#CCD5AE"),
		userBubble:   myui.Hex("#E9EDC9"),
		userBorder:   myui.Hex("#CCD5AE"),
		command:      myui.Hex("#4557A8"),
		codeBg:       myui.Hex("#E9EDC9"),
		shadow:       myui.RGBA(90, 70, 40, 0.10),
		success:      myui.Hex("#4F6B3A"),
		warning:      myui.Hex("#8A5A1F"),
		danger:       myui.Hex("#A33A2B"),
	}
}

// Background 返回窗口与工作区底色。
func (p Palette) Background() myui.Color { return p.bg }

// Frame 返回窗口四周的边框底色。
func (p Palette) Frame() myui.Color { return p.frame }

// Sidebar 返回侧栏底色。
func (p Palette) Sidebar() myui.Color { return p.sidebar }

// Surface 返回卡片与输入区底色。
func (p Palette) Surface() myui.Color { return p.surface }

// RowHover 返回行悬停底色。
func (p Palette) RowHover() myui.Color { return p.rowHover }

// Selection 返回选中行底色。
func (p Palette) Selection() myui.Color { return p.selection }

// Border 返回分隔线与卡片边框的颜色。
func (p Palette) Border() myui.Color { return p.border }

// Text 返回正文颜色。
func (p Palette) Text() myui.Color { return p.text }

// Muted 返回次要文字颜色。
func (p Palette) Muted() myui.Color { return p.muted }

// Command 返回斜杠命令名在输入框与已发送消息里的颜色。
func (p Palette) Command() myui.Color { return p.command }

// AccentInk 返回强调图标与链接的墨色。
func (p Palette) AccentInk() myui.Color { return p.accentInk }

// Accent 返回强调色（主按钮、进度条填充）。
func (p Palette) Accent() myui.Color { return p.accent }

// AccentHover 返回强调色的悬停变体。
func (p Palette) AccentHover() myui.Color { return p.accentHover }

// AccentText 返回强调色上的文字颜色。
func (p Palette) AccentText() myui.Color { return p.accentText }

// SurfaceHover 返回卡片与行悬停底色。
func (p Palette) SurfaceHover() myui.Color { return p.surfaceHover }

// Link 返回链接颜色。
func (p Palette) Link() myui.Color { return p.link }

// UserBubble 返回用户消息气泡底色。
func (p Palette) UserBubble() myui.Color { return p.userBubble }

// UserBorder 返回用户消息气泡边框色。
func (p Palette) UserBorder() myui.Color { return p.userBorder }

// CodeBg 返回代码块底色。
func (p Palette) CodeBg() myui.Color { return p.codeBg }

// Shadow 返回浮层阴影色。
func (p Palette) Shadow() myui.Color { return p.shadow }

// Success 返回成功状态颜色。
func (p Palette) Success() myui.Color { return p.success }

// Warning 返回警告状态颜色。
func (p Palette) Warning() myui.Color { return p.warning }

// Danger 返回错误与破坏性操作的文字颜色。
func (p Palette) Danger() myui.Color { return p.danger }

// IsDark 报告当前调色板是否为深色。
func (p Palette) IsDark() bool { return p.dark }

// brandSerif 是品牌字标使用的衬线字体栈。
const brandSerif = "Baskerville, Georgia, Times New Roman, serif"

// BrandMark 是绿色小芽标志，随主题使用可读的绿色。
func BrandMark(c *myui.Context, p Palette, size float32) myui.Element {
	return myui.Icon(c, IconLogo).FontSize(size).TextColor(p.Success())
}

// BrandLockup 渲染绿色小芽与衬线字标；subtitle 为空时只显示字标。
func BrandLockup(c *myui.Context, p Palette, size float32, subtitle string) myui.Element {
	row := myui.Row(c).Gap(size * 0.32).AlignItems(myui.Center)
	row.Children(func() {
		BrandMark(c, p, size*1.2)
		myui.Column(c).Gap(1).Children(func() {
			myui.Text(c, "seed").Font(brandSerif).FontSize(size * 1.12).TextColor(p.text)
			if subtitle != "" {
				myui.Text(c, subtitle).FontSize(10).TextColor(p.muted)
			}
		})
	})
	return row
}

func IconButton(c *myui.Context, p Palette, icon *myui.SVG, label string, size float32) myui.Element {
	btn := myui.ButtonBase(c).Size(size, size).Radius(size * 0.24).Center().
		Label(label).Tooltip(label)
	if btn.Hovered() {
		btn.Background(p.surfaceHover)
	}
	btn.Children(func() {
		myui.Icon(c, icon).FontSize(size * 0.48).TextColor(p.muted)
	})
	return btn
}

// CopyButton 把消息原文写入系统剪贴板，并给出轻量提示。
func CopyButton(c *myui.Context, m Model, text, label string, p Palette) myui.Element {
	return copyActionButton(c, label, p, func() {
		m.Actions.Copy(text)
		c.Toast("已复制到剪贴板")
	})
}

// CopyReplyButton 复制助手块所属整轮回复的助手正文；由 app 在点击时聚合。
func CopyReplyButton(c *myui.Context, m Model, id, label string, p Palette) myui.Element {
	return copyActionButton(c, label, p, func() {
		m.Actions.CopyReply(id)
		c.Toast("已复制到剪贴板")
	})
}

// BranchReplyButton 从该助手块所在轮次分叉出一个新会话。
func BranchReplyButton(c *myui.Context, m Model, id, label string, p Palette) myui.Element {
	return iconActionButton(c, label, p, IconBranch, func() {
		m.Actions.ForkReply(id)
	})
}

// copyActionButton 绘制带图标的复制按钮，并绑定点击动作。
func copyActionButton(c *myui.Context, label string, p Palette, fn func()) myui.Element {
	return iconActionButton(c, label, p, IconCopy, fn)
}

// iconActionButton 是消息下方的小图标按钮，带悬停底色。
func iconActionButton(c *myui.Context, label string, p Palette, icon *myui.SVG, fn func()) myui.Element {
	btn := myui.ButtonBase(c).Size(22, 22).Radius(5).Center().
		Label(label).Tooltip(label)
	if btn.Hovered() {
		btn.Background(p.surfaceHover)
	}
	btn.Children(func() {
		myui.Icon(c, icon).FontSize(12).TextColor(p.muted)
	})
	btn.OnClick(fn)
	return btn
}

// CollapseRow 在展开内容底部提供“收起”入口；长命令或长思考滚到底部即可折叠，
// 不必再滚回内容顶部的标题行。
func CollapseRow(c *myui.Context, m Model, id string, p Palette) myui.Element {
	row := myui.Row(c).FillWidth().Justify(myui.End)
	row.Children(func() {
		btn := myui.ButtonBase(c).Padding(3, 6).Radius(4).Label("收起").Tooltip("收起")
		if btn.Hovered() {
			btn.Background(p.surfaceHover)
		}
		btn.Children(func() {
			myui.Text(c, "收起").FontSize(10).TextColor(p.muted)
		})
		btn.OnClick(func() {
			m.Current.Expanded[id] = false
		})
	})
	return row
}

// Micro 是小号大写标签，用于分区、元信息和状态。
func Micro(c *myui.Context, text string, color myui.Color) myui.Element {
	return myui.Text(c, strings.ToUpper(text)).FontSize(9).
		FontWeight(600).LetterSpacing(0.9).TextColor(color)
}

// Mono 是等宽元信息，用于路径、参数和数字。
func Mono(c *myui.Context, text string, size float32, color myui.Color) myui.Element {
	return myui.Text(c, text).Font(fonts.Mono).FontSize(size).TextColor(color)
}

// StatusInline 用色点 + 大写文字表达状态，不再使用背景胶囊。
func StatusInline(c *myui.Context, label string, color myui.Color, p Palette) myui.Element {
	row := myui.Row(c).Gap(5).AlignItems(myui.Center)
	row.Children(func() {
		myui.Box(c).Size(4, 4).Radius(999).Background(color)
		Micro(c, label, p.muted)
	})
	return row
}

func ToolStatus(state domain.ToolState, p Palette) (string, myui.Color) {
	switch state {
	case domain.ToolCompleted:
		return "DONE", p.success
	case domain.ToolFailed:
		return "FAILED", p.danger
	case domain.ToolCancelled:
		return "CANCELLED", p.muted
	default:
		return "RUNNING", p.accent
	}
}

func ToolTitle(name string) string {
	name = strings.TrimSpace(name)
	if name == "" {
		return "工具"
	}
	words := strings.Fields(strings.ReplaceAll(name, "_", " "))
	for i, word := range words {
		words[i] = strings.ToUpper(word[:1]) + word[1:]
	}
	return strings.Join(words, " ")
}

// WorkspaceLabel 返回工作区路径的最后一段，供侧栏与窗口外使用。
func WorkspaceLabel(path string) string {
	return workspaceLabel(path)
}

func workspaceLabel(path string) string {
	trimmed := strings.TrimRight(strings.TrimSpace(path), "/")
	if index := strings.LastIndexByte(trimmed, '/'); index >= 0 && index < len(trimmed)-1 {
		return trimmed[index+1:]
	}
	if trimmed == "" {
		return "工作区"
	}
	return trimmed
}

// MarkdownTheme 让正文、代码块、表格使用同一套纸/墨配色。
func MarkdownTheme(p Palette, font string) *markdown.Theme {
	return &markdown.Theme{
		Font:                font,
		CodeFont:            fonts.Mono,
		FontSize:            14.5,
		LineHeight:          1.6,
		Text:                p.text,
		Muted:               p.muted,
		Link:                p.link,
		Strong:              p.text,
		Code:                p.text,
		CodeBackground:      p.codeBg,
		CodeSize:            0.86,
		CodeBlockBackground: p.codeBg,
		CodeBlockBorder:     p.border,
		CodeBlockRadius:     8,
		CodeBlockPadding:    0.8,
		BlockSpacing:        0.95,
		ItemSpacing:         0.3,
		Rule:                p.border,
		TableBorder:         p.border,
		TableHeader:         p.surfaceHover,
		QuoteBar:            p.accent,
		QuoteText:           p.muted,
	}
}
