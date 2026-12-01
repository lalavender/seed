package chat

import (
	"testing"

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
