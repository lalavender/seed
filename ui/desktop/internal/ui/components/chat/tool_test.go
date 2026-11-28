package chat

import (
	"testing"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
)

func testToolBlock(t *testing.T, expanded map[string]bool) *myui.Tester {
	t.Helper()
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{Expanded: expanded},
	}
	block := domain.Block{
		ID:         "b1",
		Kind:       domain.BlockTool,
		ToolName:   "edit",
		ToolArgs:   "path: a.go",
		ToolOutput: "Successfully replaced 1 block(s) in a.go.",
		ToolDiff:   "-1 old\n+1 new",
		Tool:       domain.ToolCompleted,
	}
	return myui.NewTester(func(c *myui.Context) {
		toolBlock(c, m, block)
	}, 800, 400)
}

func TestToolBlockCollapsesEditDiffByDefault(t *testing.T) {
	tt := testToolBlock(t, map[string]bool{})
	if tt.HasText("-1 old") || tt.HasText("+1 new") {
		t.Fatal("edit 卡片应默认折叠")
	}
}

func TestToolBlockShowsEditDiffWhenExpanded(t *testing.T) {
	tt := testToolBlock(t, map[string]bool{"b1": true})
	for _, want := range []string{"差异", "-1 old", "+1 new"} {
		if !tt.HasText(want) {
			t.Fatalf("展开的 edit 卡片缺少 %q", want)
		}
	}
	if tt.HasText("Successfully replaced") {
		t.Fatal("有 diff 时不应再显示重复的成功摘要")
	}
}

func TestToolBlockCollapseButton(t *testing.T) {
	expanded := map[string]bool{"b1": true}
	tt := testToolBlock(t, expanded)
	if !tt.HasText("收起") {
		t.Fatalf("展开的卡片缺少收起入口：%v", tt.Texts())
	}
	if err := tt.Click("收起"); err != nil {
		t.Fatalf("点击收起：%v", err)
	}
	if expanded["b1"] {
		t.Fatal("收起后卡片仍标记为展开")
	}
	tt.Frame()
	if tt.HasText("-1 old") || tt.HasText("收起") {
		t.Fatalf("收起后仍显示正文：%v", tt.Texts())
	}
}
