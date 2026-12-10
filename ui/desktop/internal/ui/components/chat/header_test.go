package chat

import (
	"testing"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

// headerModel 构造只关注目标徽标的标题栏模型；Goal 命令来自发现结果。
func headerModel(goal string, commands *[]string) components.Model {
	return components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{
			Title: "会话",
			Goal:  goal,
			Commands: []session.Command{
				{Name: "goal-status", Description: "查看当前目标与进度", Source: "extension"},
				{Name: "goal-resume", Description: "恢复暂停或阻塞的目标", Source: "extension"},
				{Name: "goal-clear", Description: "清除目标，停止自动执行", Source: "extension"},
				{Name: "review", Description: "审查改动", Source: "extension"},
			},
		},
		Actions: components.Actions{
			TogglePanel:    func() {},
			RunGoalCommand: func(text string) { *commands = append(*commands, text) },
		},
	}
}

func TestHeaderGoalChip(t *testing.T) {
	var commands []string
	m := headerModel("Goal paused: need api key", &commands)
	tt := myui.NewTester(func(c *myui.Context) {
		Header(c, m)
	}, 800, 60)
	if !tt.HasText("目标 · 已暂停") {
		t.Fatalf("目标徽标未显示：%v", tt.Texts())
	}
	if err := tt.Click("目标"); err != nil {
		t.Fatalf("点击目标徽标：%v", err)
	}
	items := tt.Menu()
	found := false
	for _, item := range items {
		if item == "恢复暂停或阻塞的目标" {
			found = true
		}
	}
	if !found {
		t.Fatalf("菜单缺少恢复命令：%v", items)
	}
	for _, unexpected := range []string{"审查改动"} {
		for _, item := range items {
			if item == unexpected {
				t.Fatalf("非 goal 命令不应出现在菜单：%v", items)
			}
		}
	}
	if err := tt.ChooseMenuItem("恢复暂停或阻塞的目标"); err != nil {
		t.Fatalf("选择恢复命令：%v", err)
	}
	if len(commands) != 1 || commands[0] != "/goal-resume" {
		t.Fatalf("命令 = %v，期望 [/goal-resume]", commands)
	}
}

func TestHeaderGoalMenuWithoutCommands(t *testing.T) {
	var commands []string
	m := headerModel("Goal paused: need key", &commands)
	m.Current.Commands = nil
	tt := myui.NewTester(func(c *myui.Context) {
		Header(c, m)
	}, 800, 60)
	if err := tt.Click("目标"); err != nil {
		t.Fatalf("点击目标徽标：%v", err)
	}
	items := tt.Menu()
	if len(items) != 1 || items[0] != "目标命令未加载" {
		t.Fatalf("未发现命令时应提示加载中：%v", items)
	}
}

func TestHeaderGoalChipHidden(t *testing.T) {
	var commands []string
	m := headerModel("", &commands)
	tt := myui.NewTester(func(c *myui.Context) {
		Header(c, m)
	}, 800, 60)
	if _, ok := tt.Find("目标"); ok {
		t.Fatalf("没有目标时不应显示徽标：%v", tt.Texts())
	}
}

func TestHeaderHasNoNewSessionOrLatest(t *testing.T) {
	var commands []string
	m := headerModel("", &commands)
	m.Current.Latest = true
	tt := myui.NewTester(func(c *myui.Context) {
		Header(c, m)
	}, 800, 60)
	if _, ok := tt.Find("新建会话"); ok {
		t.Fatalf("标题栏不应再有新建会话按钮：%v", tt.Texts())
	}
	if _, ok := tt.Find("回到最新"); ok {
		t.Fatalf("回到最新已移到输入框上方：%v", tt.Texts())
	}
	if _, ok := tt.Find("右侧面板"); !ok {
		t.Fatalf("标题栏应保留右侧面板按钮：%v", tt.Texts())
	}
}

func TestGoalStateLabel(t *testing.T) {
	p := components.NewPalette(myui.LightTheme())
	cases := map[string]string{
		"Goal complete":             "目标 · 已完成",
		"Goal blocked: missing key": "目标 · 已阻塞",
		"Goal paused: need input":   "目标 · 已暂停",
		"Goal: refactor (round 3)":  "目标 · 进行中",
	}
	for status, want := range cases {
		label, _ := goalStateLabel(status, p)
		if label != want {
			t.Fatalf("goalStateLabel(%q) = %q，期望 %q", status, label, want)
		}
	}
}

// subagentModel 构造只关注子agent 徽标的标题栏模型；opened 记录点击打开的子agent ID。
func subagentModel(subs []components.SubagentView, opened *[]string) components.Model {
	return components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{Title: "会话", Subagents: subs},
		Actions: components.Actions{
			OpenSubagent: func(id string) { *opened = append(*opened, id) },
		},
	}
}

func TestHeaderSubagentBadge(t *testing.T) {
	var opened []string
	m := subagentModel([]components.SubagentView{{
		ID:          "sub-1",
		Description: "inspect the auth flow",
		Status:      domain.SubagentRunning,
	}}, &opened)
	tt := myui.NewTester(func(c *myui.Context) {
		Header(c, m)
	}, 800, 60)
	if !tt.HasText("子agent · inspect the auth flow") {
		t.Fatalf("子agent 徽标文案不符：%v", tt.Texts())
	}
	if err := tt.Click("子agent"); err != nil {
		t.Fatalf("点击子agent 徽标：%v", err)
	}
	if len(opened) != 1 || opened[0] != "sub-1" {
		t.Fatalf("单个子agent 应直接打开：%v", opened)
	}
}

func TestHeaderSubagentBadgeStates(t *testing.T) {
	cases := []struct {
		name string
		sub  components.SubagentView
		want string
	}{
		{"已完成", components.SubagentView{ID: "sub-1", Description: "读配置", Status: domain.SubagentCompleted}, "子agent · 读配置 · 已完成"},
		{"失败", components.SubagentView{ID: "sub-2", Description: "读配置", Status: domain.SubagentFailed}, "子agent · 读配置 · 失败"},
		{"无描述", components.SubagentView{ID: "sub-3", Status: domain.SubagentRunning}, "子agent"},
	}
	for _, tt := range cases {
		var opened []string
		m := subagentModel([]components.SubagentView{tt.sub}, &opened)
		tester := myui.NewTester(func(c *myui.Context) {
			Header(c, m)
		}, 800, 60)
		if !tester.HasText(tt.want) {
			t.Fatalf("%s 文案 = %q 未显示：%v", tt.name, tt.want, tester.Texts())
		}
	}
}

func TestHeaderSubagentMenuForParallel(t *testing.T) {
	var opened []string
	subs := []components.SubagentView{
		{ID: "sub-1", Description: "读配置", Status: domain.SubagentCompleted},
		{ID: "sub-2", Description: "跑测试", Status: domain.SubagentRunning},
	}
	m := subagentModel(subs, &opened)
	tt := myui.NewTester(func(c *myui.Context) {
		Header(c, m)
	}, 800, 60)
	if !tt.HasText("子agent · 2") {
		t.Fatalf("多个子agent 应显示数量：%v", tt.Texts())
	}
	if err := tt.Click("子agent"); err != nil {
		t.Fatalf("点击子agent 徽标：%v", err)
	}
	items := tt.Menu()
	want := []string{"跑测试 · 运行中", "读配置 · 已完成"}
	if len(items) != len(want) || items[0] != want[0] || items[1] != want[1] {
		t.Fatalf("菜单顺序不符（运行中优先）：%v", items)
	}
	if err := tt.ChooseMenuItem("跑测试 · 运行中"); err != nil {
		t.Fatalf("选择菜单项：%v", err)
	}
	if len(opened) != 1 || opened[0] != "sub-2" {
		t.Fatalf("菜单选择应打开对应 ID：%v", opened)
	}
}

func TestHeaderSubagentBadgeHidden(t *testing.T) {
	var opened []string
	m := subagentModel(nil, &opened)
	tt := myui.NewTester(func(c *myui.Context) {
		Header(c, m)
	}, 800, 60)
	if _, ok := tt.Find("子agent"); ok {
		t.Fatalf("没有子agent 时不应显示徽标：%v", tt.Texts())
	}
}

func TestHeaderSessionActions(t *testing.T) {
	archivedID, deletedID := "", ""
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{ID: "s1", Title: "会话", Manageable: true},
		Actions: components.Actions{
			ToggleSessionArchive: func(id string) { archivedID = id },
			DeleteSession:        func(id string) { deletedID = id },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Header(c, m)
	}, 800, 60)
	if err := tt.Click("归档"); err != nil {
		t.Fatalf("点击归档：%v", err)
	}
	if archivedID != "s1" || deletedID != "" {
		t.Fatalf("归档动作 = %q，删除动作 = %q", archivedID, deletedID)
	}
	if err := tt.Click("删除"); err != nil {
		t.Fatalf("点击删除：%v", err)
	}
	if deletedID != "s1" {
		t.Fatalf("删除动作 = %q", deletedID)
	}
}

func TestHeaderArchiveLabelForArchivedSession(t *testing.T) {
	toggled := ""
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{ID: "s1", Title: "会话", Archived: true, Manageable: true},
		Actions: components.Actions{
			ToggleSessionArchive: func(id string) { toggled = id },
			DeleteSession:        func(string) {},
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Header(c, m)
	}, 800, 60)
	if err := tt.Click("取消归档"); err != nil {
		t.Fatalf("点击取消归档：%v", err)
	}
	if toggled != "s1" {
		t.Fatalf("取消归档动作 = %q", toggled)
	}
}

func TestHeaderSessionActionsHiddenForDraft(t *testing.T) {
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{ID: "draft", Title: "新会话", Manageable: false},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Header(c, m)
	}, 800, 60)
	if _, ok := tt.Find("归档"); ok {
		t.Fatalf("草稿不应显示归档：%v", tt.Texts())
	}
	if _, ok := tt.Find("删除"); ok {
		t.Fatalf("草稿不应显示删除：%v", tt.Texts())
	}
}

func TestHeaderSessionActionsAreCentered(t *testing.T) {
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{ID: "s1", Title: "会话", Manageable: true},
		Actions: components.Actions{
			ToggleSessionArchive: func(string) {},
			DeleteSession:        func(string) {},
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Header(c, m)
	}, 800, 60)
	archive, ok := tt.Find("归档")
	if !ok {
		t.Fatal("找不到归档按钮")
	}
	remove, ok := tt.Find("删除")
	if !ok {
		t.Fatal("找不到删除按钮")
	}
	center := (archive.X + remove.X + remove.W) / 2
	if center < 396 || center > 404 {
		t.Fatalf("归档/删除未居中：center=%.1f archive=%+v delete=%+v", center, archive, remove)
	}
}
