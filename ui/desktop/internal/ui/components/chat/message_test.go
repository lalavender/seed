package chat

import (
	"testing"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components"
)

// 已识别的斜杠命令在已发送消息里用命令色，未识别的普通消息不着色。
func TestUserMessageHighlightsCommand(t *testing.T) {
	commands := []session.Command{
		{Name: "skill:pdf", Description: "处理 PDF", Source: "skill", SourcePath: "/tmp/skills/pdf/SKILL.md"},
	}
	blue := func(text string) int {
		block := domain.Block{ID: "b1", Kind: domain.BlockUser, Text: text}
		m := components.Model{
			Palette:     components.NewPalette(myui.DarkTheme()),
			ModelLabels: []string{"模型"},
			Current:     components.SessionView{Commands: commands},
		}
		tt := myui.NewTester(func(c *myui.Context) { userMessage(c, m, block) }, 800, 300)
		tt.SetDark(true)
		tt.Frame()
		return bluePixels(tt.Image())
	}
	if got := blue("/skill:pdf 处理这个文件"); got == 0 {
		t.Fatalf("已识别命令应着色，蓝色像素 = %d", got)
	}
	if got := blue("/nope 处理这个文件"); got != 0 {
		t.Fatalf("未识别命令不应着色，蓝色像素 = %d", got)
	}
}

// 技能命令在消息里可点击打开来源文档；普通消息点击没有动作。
func TestUserMessageSkillCommandOpensDoc(t *testing.T) {
	commands := []session.Command{
		{Name: "skill:pdf", Source: "skill", SourcePath: "/tmp/skills/pdf/SKILL.md"},
		{Name: "review", Source: "extension"},
	}
	opened := ""
	render := func(text string) *myui.Tester {
		block := domain.Block{ID: "b1", Kind: domain.BlockUser, Text: text}
		m := components.Model{
			Palette:     components.NewPalette(myui.DarkTheme()),
			ModelLabels: []string{"模型"},
			Current:     components.SessionView{Commands: commands},
			Actions:     components.Actions{OpenPanelFile: func(path string) { opened = path }},
		}
		return myui.NewTester(func(c *myui.Context) { userMessage(c, m, block) }, 800, 300)
	}
	tt := render("/skill:pdf 处理这个文件")
	if err := tt.Click("/skill:pdf"); err != nil {
		t.Fatalf("点击技能命令：%v", err)
	}
	if opened != "/tmp/skills/pdf/SKILL.md" {
		t.Fatalf("技能命令应打开文档：%q", opened)
	}
	opened = ""
	plain := render("普通消息，不是命令")
	if err := plain.Click("普通消息，不是命令"); err != nil {
		t.Fatalf("点击普通消息：%v", err)
	}
	if opened != "" {
		t.Fatalf("普通消息不应打开文档：%q", opened)
	}
}

// 历史会话里以斜杠开头的消息会触发一次命令加载，加载后才能着色与点击。
func TestUserMessageLoadsCommands(t *testing.T) {
	ensured := 0
	m := components.Model{
		Palette:     components.NewPalette(myui.DarkTheme()),
		ModelLabels: []string{"模型"},
		Current:     components.SessionView{},
		Actions:     components.Actions{EnsureCommands: func() { ensured++ }},
	}
	render := func(text string) {
		block := domain.Block{ID: "b1", Kind: domain.BlockUser, Text: text}
		myui.NewTester(func(c *myui.Context) { userMessage(c, m, block) }, 800, 200).Frame()
	}
	render("/skill:pdf 处理这个文件")
	if ensured == 0 {
		t.Fatal("斜杠消息应触发命令加载")
	}
	count := ensured
	render("普通消息")
	if ensured != count {
		t.Fatalf("普通消息不应触发命令加载：%d", ensured)
	}
}

// skillBlock 是 seed 展开 /skill:pdf 后的用户消息原文，正文里带一个可搜索的标记。
const skillBlock = "<skill name=\"pdf\" location=\"/tmp/skills/pdf/SKILL.md\">\n" +
	"References are relative to /tmp/skills/pdf.\n\nSKILL 正文不应出现在会话\n</skill>\n\n处理这个文件"

// 展开后的技能消息显示成原来的 /skill:<名字> 命令，不渲染 SKILL.md 正文。
func TestUserMessageShowsSkillCommand(t *testing.T) {
	opened := ""
	m := components.Model{
		Palette:     components.NewPalette(myui.DarkTheme()),
		ModelLabels: []string{"模型"},
		Current:     components.SessionView{},
		Actions:     components.Actions{OpenPanelFile: func(path string) { opened = path }},
	}
	block := domain.Block{ID: "b1", Kind: domain.BlockUser, Text: skillBlock}
	tt := myui.NewTester(func(c *myui.Context) { userMessage(c, m, block) }, 800, 300)
	tt.SetDark(true)
	tt.Frame()
	if !tt.HasText("/skill:pdf") {
		t.Fatalf("会话页应显示命令文本：%v", tt.Texts())
	}
	if tt.HasText("SKILL 正文不应出现在会话") {
		t.Fatalf("技能正文不应出现在会话页：%v", tt.Texts())
	}
	if got := bluePixels(tt.Image()); got == 0 {
		t.Fatalf("命令名应使用命令色，蓝色像素 = %d", got)
	}
	if err := tt.Click("/skill:pdf"); err != nil {
		t.Fatalf("点击技能命令：%v", err)
	}
	if opened != "/tmp/skills/pdf/SKILL.md" {
		t.Fatalf("技能命令应打开块里的文档：%q", opened)
	}
}

// 复制技能消息得到还原后的命令文本，而不是展开块。
func TestUserMessageCopiesSkillCommand(t *testing.T) {
	copied := ""
	m := components.Model{
		Palette:     components.NewPalette(myui.DarkTheme()),
		ModelLabels: []string{"模型"},
		Current:     components.SessionView{},
		Actions:     components.Actions{Copy: func(text string) { copied = text }},
	}
	block := domain.Block{ID: "b1", Kind: domain.BlockUser, Text: skillBlock}
	tt := myui.NewTester(func(c *myui.Context) { userMessage(c, m, block) }, 800, 300)
	tt.SetDark(true)
	tt.Frame()
	if err := tt.Click("复制消息"); err != nil {
		t.Fatalf("点击复制：%v", err)
	}
	if copied != "/skill:pdf 处理这个文件" {
		t.Fatalf("复制内容 = %q，期望 %q", copied, "/skill:pdf 处理这个文件")
	}
}
