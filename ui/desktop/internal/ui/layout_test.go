package ui

import (
	"testing"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/fonts"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components"
	"seed-desktop/internal/ui/components/sidebar"
	"seed-desktop/internal/ui/settings"
)

func TestProjectsKeepEmptyWorkspace(t *testing.T) {
	a := &app{chats: []*chat{newChat("s1", "会话", "~/x", 0, false)}}
	a.side = sidebar.New()
	a.side.Workspaces = []string{"~/x", "~/y"}
	projects, index := a.projects()
	if len(projects) != 2 {
		t.Fatalf("空项目应保留：projects=%d", len(projects))
	}
	if p := projects[index["~/y"]]; len(p.Sessions) != 0 {
		t.Fatalf("~/y 不应有会话：%d", len(p.Sessions))
	}
}

func TestAdoptPendingRemembersWorkspace(t *testing.T) {
	a := &app{side: sidebar.New()}
	a.pending = newChat("s9", "新会话", "~/z", 0, false)
	a.adoptPending(a.pending)
	if len(a.side.Workspaces) != 1 || a.side.Workspaces[0] != "~/z" {
		t.Fatalf("工作区未记录：%v", a.side.Workspaces)
	}
}

// TestLayoutRendersSubagentPage 确认详情页替换会话主区域，返回后由会话视图接管。
func TestLayoutRendersSubagentPage(t *testing.T) {
	a := &app{side: sidebar.New(), settings: settings.State{Font: fonts.UI}}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.state.Blocks = []domain.Block{{ID: "a1", Kind: domain.BlockAssistant, Text: "主会话正文"}}
	c.state.Subagents = []domain.SubagentState{{
		ID:          "sub-1",
		Description: "inspect the auth flow",
		Status:      domain.SubagentRunning,
		State: domain.SessionState{Blocks: []domain.Block{
			{ID: "b1", Kind: domain.BlockAssistant, Text: "子agent正文"},
		}},
	}}
	a.chats = []*chat{c}
	a.selected = c.id

	tt := myui.NewTester(a.layout, 1180, 780)
	if !tt.HasText("主会话正文") || !tt.HasText("子agent · inspect the auth flow") {
		t.Fatalf("会话视图应显示正文与子agent 徽标：%v", tt.Texts())
	}
	if err := tt.Click("子agent"); err != nil {
		t.Fatalf("点击子agent 徽标：%v", err)
	}
	if c.subagentOpenID != "sub-1" {
		t.Fatalf("应按 ID 打开详情页：%q", c.subagentOpenID)
	}
	if !tt.HasText("子agent正文") {
		t.Fatalf("主区域应渲染子agent 详情页：%v", tt.Texts())
	}
	if tt.HasText("主会话正文") {
		t.Fatalf("详情页应替换会话正文：%v", tt.Texts())
	}
	if _, ok := tt.Find("右侧面板"); ok {
		t.Fatalf("详情页应替换标题栏：%v", tt.Texts())
	}
	if err := tt.Click("返回"); err != nil {
		t.Fatalf("点击返回：%v", err)
	}
	if c.subagentOpenID != "" {
		t.Fatalf("返回应清空打开状态：%q", c.subagentOpenID)
	}
	if !tt.HasText("主会话正文") {
		t.Fatalf("返回后应恢复会话视图：%v", tt.Texts())
	}
}

// TestSubagentModelLabel 覆盖模型显示名解析：父会话模型列表优先，其次 live 名字，最后 id。
func TestSubagentModelLabel(t *testing.T) {
	c := newChat("s1", "会话", "~/x", 0, false)
	c.models = []session.Model{
		{Provider: "anthropic", ID: "claude-x", Name: "Claude X"},
	}
	tests := []struct {
		name string
		sub  domain.SubagentState
		want string
	}{
		{"父会话同模型", domain.SubagentState{ModelProvider: "anthropic", ModelID: "claude-x"}, "Claude X"},
		{"live 名字兜底", domain.SubagentState{ModelProvider: "openai", ModelID: "gpt-x", ModelName: "GPT X"}, "GPT X"},
		{"id 兜底", domain.SubagentState{ModelProvider: "openai", ModelID: "gpt-x"}, "gpt-x"},
		{"没有模型信息", domain.SubagentState{}, ""},
	}
	for _, tt := range tests {
		if got := c.subagentModelLabel(tt.sub); got != tt.want {
			t.Fatalf("%s 标签 = %q，期望 %q", tt.name, got, tt.want)
		}
	}

	// 视图投影带上标签，标题栏与详情页共用同一解析结果。
	c.state.Subagents = []domain.SubagentState{{
		ID: "sub-1", Status: domain.SubagentRunning,
		ModelProvider: "anthropic", ModelID: "claude-x",
	}}
	views := c.subagentsView()
	if len(views) != 1 || views[0].ModelLabel != "Claude X" {
		t.Fatalf("标题栏视图缺少模型标签：%+v", views)
	}
	c.subagentOpenID = "sub-1"
	if view := c.subagentView(); view == nil || view.ModelLabel != "Claude X" {
		t.Fatalf("详情页视图缺少模型标签：%+v", view)
	}
}

func TestSessionViewProjectsHeaderActions(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, false)
	a.chats = []*chat{c}
	a.selected = c.id
	a.side.Archived[c.id] = true
	m := a.model(c, components.NewPalette(myui.LightTheme()))
	if m.Current.ID != "s1" || !m.Current.Archived || !m.Current.Manageable {
		t.Fatalf("会话标题动作投影不符：%+v", m.Current)
	}

	a.pending = newChat("draft", "新会话", "~/x", 0, false)
	m = a.model(a.pending, components.NewPalette(myui.LightTheme()))
	if m.Current.ID != "draft" || m.Current.Manageable {
		t.Fatalf("草稿不应允许归档/删除：%+v", m.Current)
	}
}
