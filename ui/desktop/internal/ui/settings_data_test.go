package ui

import (
	"testing"

	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components/sidebar"
)

func TestSettingsCatalogReflectsCurrentSession(t *testing.T) {
	a := &app{
		side:            sidebar.New(),
		thinkingByModel: map[string]string{"p/alpha": "high"},
	}
	c := newChat("s1", "会话", "/w", 0, false)
	c.models = []session.Model{
		{Provider: "p", ID: "alpha", Name: "Alpha"},
		{Provider: "p", ID: "beta", Name: "Beta"},
	}
	c.model = 1
	c.attached = true
	c.state.ThinkingLevel = "medium"
	a.chats = []*chat{c}
	a.selected = c.id

	rows, providers := a.settingsCatalog()
	if len(rows) != 2 {
		t.Fatalf("模型数量 = %d", len(rows))
	}
	if !rows[1].Current || rows[1].Thinking != "medium" {
		t.Fatalf("当前模型投影不符：%+v", rows[1])
	}
	if rows[0].Thinking != "high" {
		t.Fatalf("模型偏好未恢复：%+v", rows[0])
	}
	if len(providers) != 1 || providers[0].Count != 2 {
		t.Fatalf("供应商数量不符：%+v", providers)
	}

	a.selectCatalogModel("p", "alpha", "Alpha")
	if c.model != 0 || c.pendingModel == nil || c.pendingModel.ID != "alpha" {
		t.Fatalf("切换模型未生效：model=%d pending=%+v", c.model, c.pendingModel)
	}
	a.settingsThinking("p", "alpha", "low")
	if c.state.ThinkingLevel != "low" || a.thinkingByModel["p/alpha"] != "low" {
		t.Fatalf("当前模型思考强度未应用：%+v", c.state.ThinkingLevel)
	}
	a.settingsThinking("p", "beta", "xhigh")
	if a.thinkingByModel["p/beta"] != "xhigh" {
		t.Fatalf("非当前模型偏好未保存：%+v", a.thinkingByModel)
	}
}

func TestSettingsCatalogAddsModelMissingFromSessionList(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "/w", 0, false)
	c.models = []session.Model{{Provider: "p", ID: "alpha", Name: "Alpha"}}
	c.model = 0
	c.attached = true
	a.chats = []*chat{c}
	a.selected = c.id

	a.selectCatalogModel("q", "beta", "Beta")
	if c.model != 1 || c.models[1].ID != "beta" {
		t.Fatalf("目录模型未补进会话列表：model=%d models=%+v", c.model, c.models)
	}
	if c.pendingModel == nil || c.pendingModel.Provider != "q" {
		t.Fatalf("未排队的目录模型切换：%+v", c.pendingModel)
	}
}

func TestDisplayConfigPathShortensHomeOnly(t *testing.T) {
	t.Setenv("HOME", "/Users/example")
	cases := map[string]string{
		"/Users/example/Library/Application Support/seed-desktop/settings.json": "~/Library/Application Support/seed-desktop/settings.json",
		"/Users/example":                "~",
		"/Users/example2/settings.json": "/Users/example2/settings.json",
		"":                              "未找到配置文件",
	}
	for input, want := range cases {
		if got := displayConfigPath(input); got != want {
			t.Fatalf("displayConfigPath(%q) = %q，期望 %q", input, got, want)
		}
	}
}
