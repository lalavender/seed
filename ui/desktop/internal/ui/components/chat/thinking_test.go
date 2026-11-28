package chat

import (
	"strings"
	"testing"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
)

func TestThinkingPreview(t *testing.T) {
	cases := map[string]string{
		"":              "",
		"\n\n":          "",
		"## 结论\n正文":     "结论 正文",
		"第一段\n\n第二段":    "第一段 第二段",
		"  前导空格\t制表符  ": "前导空格 制表符",
	}
	for input, want := range cases {
		if got := thinkingPreview(input); got != want {
			t.Fatalf("thinkingPreview(%q) = %q，期望 %q", input, got, want)
		}
	}

	long := strings.Repeat("长", 200)
	got := thinkingPreview(long)
	if runes := []rune(got); len(runes) != 161 || runes[160] != '…' {
		t.Fatalf("超长摘要截断错误：%d 个字符", len(runes))
	}
}

func TestThinkingBlockCollapseButton(t *testing.T) {
	expanded := map[string]bool{"b1": true}
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{Expanded: expanded},
	}
	block := domain.Block{ID: "b1", Kind: domain.BlockThinking, Text: "长思考内容"}
	tt := myui.NewTester(func(c *myui.Context) {
		thinkingBlock(c, m, block)
	}, 800, 400)
	if !tt.HasText("收起") {
		t.Fatalf("展开的思考缺少收起入口：%v", tt.Texts())
	}
	if err := tt.Click("收起"); err != nil {
		t.Fatalf("点击收起：%v", err)
	}
	if expanded["b1"] {
		t.Fatal("收起后思考仍标记为展开")
	}
	tt.Frame()
	if tt.HasText("收起") {
		t.Fatalf("收起后仍显示入口：%v", tt.Texts())
	}
}
