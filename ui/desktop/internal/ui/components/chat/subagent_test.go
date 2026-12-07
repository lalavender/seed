package chat

import (
	"strings"
	"testing"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

// subagentPageModel 构造只关注详情页内容的模型；closed 记录返回按钮的点击。
func subagentPageModel(sub *components.SubagentView, closed *int) components.Model {
	return components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current:     components.SessionView{Subagent: sub},
		Actions: components.Actions{
			CloseSubagent: func() { *closed++ },
		},
	}
}

// subagentBlockModel 构造带转录块的详情页模型；list 与 expanded 是该子agent 自己的界面状态。
func subagentBlockModel(blocks []domain.Block) (components.Model, map[string]bool) {
	expanded := map[string]bool{}
	list := myui.ListState{}
	var closed int
	sub := &components.SubagentView{
		ID:          "sub-1",
		Description: "inspect the auth flow",
		Status:      domain.SubagentRunning,
		Blocks:      blocks,
		List:        &list,
		Expanded:    expanded,
	}
	return subagentPageModel(sub, &closed), expanded
}

func TestSubagentPageRendersTranscript(t *testing.T) {
	blocks := []domain.Block{
		{ID: "b1", Kind: domain.BlockUser, Text: "看看登录入口"},
		{ID: "b2", Kind: domain.BlockThinking, Text: "先看调用点 THINKING_END"},
		{ID: "b3", Kind: domain.BlockTool, ToolName: "bash", ToolArgs: "echo hi",
			ToolOutput: "tool-output", Tool: domain.ToolCompleted},
		{ID: "b4", Kind: domain.BlockAssistant, Text: "登录入口在 `auth.py`"},
	}
	m, expanded := subagentBlockModel(blocks)
	tt := myui.NewTester(func(c *myui.Context) {
		SubagentPage(c, m)
	}, 900, 700)
	// 顶部元信息与正文与主会话同构：问题、回复可见，思考与工具默认折叠。
	for _, want := range []string{"inspect the auth flow", "运行中", "sub-1", "看看登录入口", "登录入口在"} {
		if !tt.HasText(want) {
			t.Fatalf("详情页缺少 %q：%v", want, tt.Texts())
		}
	}
	if tt.HasText("THINKING_END") || tt.HasText("tool-output") {
		t.Fatalf("思考与工具应默认折叠：%v", tt.Texts())
	}
	if !tt.HasText("思考 1") || !tt.HasText("工具 1") {
		t.Fatalf("折叠组摘要不符：%v", tt.Texts())
	}
	// 展开折叠组与工具卡片的路径与主会话一致，展开状态写进该子agent 自己的 map。
	if err := tt.Click("思考与工具调用"); err != nil {
		t.Fatalf("展开折叠组：%v", err)
	}
	if !expanded["process:b2"] {
		t.Fatalf("折叠组未展开：%+v", expanded)
	}
	if err := tt.Click("Bash"); err != nil {
		t.Fatalf("展开工具卡片：%v", err)
	}
	if !expanded["b3"] || !tt.HasText("tool-output") {
		t.Fatalf("工具卡片展开不符：%+v", expanded)
	}
	if err := tt.Click("返回"); err != nil {
		t.Fatalf("点击返回：%v", err)
	}
}

func TestSubagentPageBack(t *testing.T) {
	var closed int
	sub := &components.SubagentView{ID: "sub-1", Description: "任务", Status: domain.SubagentRunning,
		List: &myui.ListState{}, Expanded: map[string]bool{}}
	m := subagentPageModel(sub, &closed)
	tt := myui.NewTester(func(c *myui.Context) {
		SubagentPage(c, m)
	}, 900, 700)
	if err := tt.Click("返回"); err != nil {
		t.Fatalf("点击返回：%v", err)
	}
	if closed != 1 {
		t.Fatalf("返回应关闭详情页：%d", closed)
	}
}

func TestSubagentPagePlaceholders(t *testing.T) {
	tests := []struct {
		name string
		sub  *components.SubagentView
		want string
	}{
		{"加载中", &components.SubagentView{Status: domain.SubagentCompleted, Loading: true}, "正在加载子agent记录"},
		{"加载失败", &components.SubagentView{Status: domain.SubagentCompleted, Error: "读取子会话：权限不足"}, "子agent 记录加载失败"},
		{"运行中无输出", &components.SubagentView{Status: domain.SubagentRunning}, "等待子agent输出"},
		{"结束后无输出", &components.SubagentView{Status: domain.SubagentCompleted}, "子agent 没有输出"},
	}
	for _, tt := range tests {
		var closed int
		sub := tt.sub
		sub.ID = "sub-1"
		sub.List = &myui.ListState{}
		sub.Expanded = map[string]bool{}
		m := subagentPageModel(sub, &closed)
		tester := myui.NewTester(func(c *myui.Context) {
			SubagentPage(c, m)
		}, 900, 700)
		if !tester.HasText(tt.want) {
			t.Fatalf("%s 占位缺失 %q：%v", tt.name, tt.want, tester.Texts())
		}
	}
	// 错误文本显示在页面顶部。
	var closed int
	sub := &components.SubagentView{ID: "sub-1", Status: domain.SubagentFailed,
		Error: "读取子会话：权限不足", List: &myui.ListState{}, Expanded: map[string]bool{}}
	tester := myui.NewTester(func(c *myui.Context) {
		SubagentPage(c, subagentPageModel(sub, &closed))
	}, 900, 700)
	if !tester.HasText("读取子会话：权限不足") {
		t.Fatalf("顶部应显示错误文本：%v", tester.Texts())
	}
	if !strings.Contains(strings.Join(tester.Texts(), "\n"), "失败") {
		t.Fatalf("顶部应显示失败状态：%v", tester.Texts())
	}
}

// TestSubagentPageHidesMainActions 确认详情页正文不提供绑定主会话块 ID 的复制/分叉按钮。
func TestSubagentPageHidesMainActions(t *testing.T) {
	m, _ := subagentBlockModel([]domain.Block{
		{ID: "b1", Kind: domain.BlockAssistant, Text: "回复"},
	})
	tt := myui.NewTester(func(c *myui.Context) {
		SubagentPage(c, m)
	}, 900, 700)
	if _, ok := tt.Find("复制回答"); ok {
		t.Fatalf("详情页不应有复制整轮按钮：%v", tt.Texts())
	}
	if _, ok := tt.Find("分叉会话"); ok {
		t.Fatalf("详情页不应有分叉按钮：%v", tt.Texts())
	}
}

// TestSubagentTranscriptModelClearsHostActions 确认子视图 Model 不携带作用于父会话的宿主动作，
// 并使用子会话自己的 Busy 与模型下标。
func TestSubagentTranscriptModelClearsHostActions(t *testing.T) {
	copyReply, forkReply := false, false
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"主会话模型"},
		Current:     components.SessionView{ModelIndex: 3, Busy: true},
		Actions: components.Actions{
			CopyReply: func(string) { copyReply = true },
			ForkReply: func(string) { forkReply = true },
		},
	}
	running := subagentTranscriptModel(m, &components.SubagentView{Status: domain.SubagentRunning})
	if running.Actions.CopyReply != nil || running.Actions.ForkReply != nil {
		t.Fatal("子视图不应保留整轮复制与分叉动作")
	}
	if !running.Current.Busy {
		t.Fatal("运行中的子agent Busy 应为 true")
	}
	// 没有子会话模型信息时沿用父会话的标签与下标。
	if running.Current.ModelIndex != 3 || len(running.ModelLabels) != 1 ||
		running.ModelLabels[0] != "主会话模型" {
		t.Fatalf("无模型信息时应沿用父会话标签：%d/%v", running.Current.ModelIndex, running.ModelLabels)
	}
	if running.Current.Expanded == nil || running.Current.List == nil {
		t.Fatal("子视图应初始化 List 与 Expanded")
	}
	completed := subagentTranscriptModel(m, &components.SubagentView{Status: domain.SubagentCompleted})
	if completed.Current.Busy {
		t.Fatal("已结束的子agent Busy 应为 false")
	}
	if copyReply || forkReply {
		t.Fatal("宿主动作不应被调用")
	}

	// 有子会话模型信息时只显示它，下标归零。
	labelled := subagentTranscriptModel(m, &components.SubagentView{Status: domain.SubagentCompleted, ModelLabel: "子会话模型"})
	if labelled.Current.ModelIndex != 0 || len(labelled.ModelLabels) != 1 ||
		labelled.ModelLabels[0] != "子会话模型" {
		t.Fatalf("子会话模型标签不符：%d/%v", labelled.Current.ModelIndex, labelled.ModelLabels)
	}
}

// TestSubagentPageShowsSubagentModel 确认详情页 assistant 头显示子会话模型，而不是父会话第 0 项。
func TestSubagentPageShowsSubagentModel(t *testing.T) {
	blocks := []domain.Block{{ID: "b1", Kind: domain.BlockAssistant, Text: "子会话回复"}}
	m, _ := subagentBlockModel(blocks)
	m.ModelLabels = []string{"父会话模型", "其他模型"}
	sub := m.Current.Subagent
	sub.ModelLabel = "子会话模型"
	tt := myui.NewTester(func(c *myui.Context) {
		SubagentPage(c, m)
	}, 900, 700)
	if !tt.HasText("子会话模型") {
		t.Fatalf("详情页应显示子会话模型：%v", tt.Texts())
	}
	if tt.HasText("父会话模型") || tt.HasText("其他模型") {
		t.Fatalf("详情页不应显示父会话的模型标签：%v", tt.Texts())
	}

	// 没有模型信息时沿用父会话第 0 项。
	sub.ModelLabel = ""
	tt = myui.NewTester(func(c *myui.Context) {
		SubagentPage(c, m)
	}, 900, 700)
	if !tt.HasText("父会话模型") {
		t.Fatalf("无模型信息时应沿用父会话标签：%v", tt.Texts())
	}
}

// TestSubagentPageToleratesMissingHostFields 确认模型标签为空、List/Expanded 未初始化时详情页仍可渲染。
func TestSubagentPageToleratesMissingHostFields(t *testing.T) {
	sub := &components.SubagentView{
		ID:     "sub-1",
		Status: domain.SubagentCompleted,
		Blocks: []domain.Block{
			{ID: "b1", Kind: domain.BlockAssistant, Text: "子会话回复"},
			{ID: "b2", Kind: domain.BlockTool, ToolName: "bash", ToolArgs: "echo hi",
				ToolOutput: "done", Tool: domain.ToolCompleted},
		},
	}
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{Subagent: sub},
		Actions: components.Actions{CloseSubagent: func() {}},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		SubagentPage(c, m)
	}, 900, 700)
	if !tt.HasText("子会话回复") || !tt.HasText("工具 1") {
		t.Fatalf("详情页渲染不完整：%v", tt.Texts())
	}
	if err := tt.Click("思考与工具调用"); err != nil {
		t.Fatalf("展开折叠组：%v", err)
	}
	if !tt.HasText("Bash") {
		t.Fatalf("折叠组内应显示工具卡：%v", tt.Texts())
	}
	if err := tt.Click("Bash"); err != nil {
		t.Fatalf("展开工具卡片：%v", err)
	}
	if !tt.HasText("done") {
		t.Fatalf("工具输出未显示：%v", tt.Texts())
	}
}
