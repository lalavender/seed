package chat

import (
	"strings"
	"testing"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

func TestProcessGroupFoldsWithoutChangingInnerState(t *testing.T) {
	thinking := "思考开头 " + strings.Repeat("x", 200) + " THINKING_END"
	blocks := []domain.Block{
		{ID: "u1", Kind: domain.BlockUser, Text: "问题"},
		{ID: "t1", Kind: domain.BlockThinking, Text: thinking},
		{ID: "x1", Kind: domain.BlockTool, ToolName: "bash", ToolArgs: "echo hi",
			ToolOutput: "tool-output", Tool: domain.ToolCompleted},
		{ID: "a1", Kind: domain.BlockAssistant, Text: "最终回复"},
	}
	expanded := map[string]bool{}
	list := myui.ListState{}
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			Rows:     components.TranscriptRows(blocks),
			List:     &list,
			Expanded: expanded,
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Transcript(c, m)
	}, 900, 700)
	if !tt.HasText("问题") || !tt.HasText("最终回复") {
		t.Fatalf("用户问题与回复应默认可见：%v", tt.Texts())
	}
	if tt.HasText("思考开头") || tt.HasText("echo hi") || tt.HasText("tool-output") {
		t.Fatalf("思考和工具应默认折叠：%v", tt.Texts())
	}
	if !tt.HasText("思考 1") || !tt.HasText("工具 1") {
		t.Fatalf("折叠组应显示步骤摘要：%v", tt.Texts())
	}
	if err := tt.Click("思考与工具调用"); err != nil {
		t.Fatalf("展开折叠组：%v", err)
	}
	if !expanded["process:t1"] {
		t.Fatal("折叠组应展开")
	}
	if expanded["t1"] || expanded["x1"] {
		t.Fatalf("展开折叠组不应打开内部条目：%+v", expanded)
	}
	if !tt.HasText("思考开头") || !tt.HasText("echo hi") {
		t.Fatalf("展开折叠组后应恢复原有思考和工具标题：%v", tt.Texts())
	}
	if tt.HasText("THINKING_END") || tt.HasText("tool-output") {
		t.Fatalf("思考与工具内容应保持各自折叠状态：%v", tt.Texts())
	}
	if err := tt.Click("思考"); err != nil {
		t.Fatalf("展开思考：%v", err)
	}
	if !tt.HasText("THINKING_END") {
		t.Fatalf("单独展开思考后应显示全文：%v", tt.Texts())
	}
	if err := tt.Click("Bash"); err != nil {
		t.Fatalf("展开工具：%v", err)
	}
	if !tt.HasText("tool-output") {
		t.Fatalf("单独展开工具后应显示输出：%v", tt.Texts())
	}
}

func TestTranscriptWelcomeShowsBrand(t *testing.T) {
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current:     components.SessionView{},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Transcript(c, m)
	}, 900, 700)
	for _, text := range []string{"seed", "本地 AI 编程代理", "输入问题开始"} {
		if !tt.HasText(text) {
			t.Fatalf("欢迎页缺少 %q：%v", text, tt.Texts())
		}
	}
}
