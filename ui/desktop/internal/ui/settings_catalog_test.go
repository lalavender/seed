package ui

import (
	"strings"
	"testing"

	"github.com/egoist/mygo"
	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/session"
	"seed-desktop/internal/session/fake"
	"seed-desktop/internal/ui/components/sidebar"
	"seed-desktop/internal/ui/settings"
)

func newCatalogTestApp(t *testing.T) (*app, *fake.Client, *chat) {
	t.Helper()
	client, err := fake.New(fake.Config{FixtureDir: "../rpc/fixtures/text_stream"})
	if err != nil {
		t.Fatalf("创建 fake：%v", err)
	}
	t.Cleanup(func() { _ = client.Close() })
	a := &app{
		side:             sidebar.New(),
		settings:         settings.State{Category: 1, Font: "Builtin"},
		fontsLoaded:      true,
		thinkingByModel:  map[string]string{},
		modelTesting:     map[string]bool{},
		modelTestResults: map[string]session.ModelTestResult{},
	}
	c := newChat("s1", "会话", "/w", 0, false)
	c.models = []session.Model{
		{Provider: "anthropic", ID: "claude-sonnet-4-5", Name: "Sonnet 4.5"},
		{Provider: "openai", ID: "gpt-5.1", Name: "GPT-5.1"},
	}
	c.model = 0
	c.attached = true
	c.client = client
	a.chats = []*chat{c}
	a.selected = c.id
	return a, client, c
}

func TestSettingsLoadsCatalogFromClient(t *testing.T) {
	a, _, _ := newCatalogTestApp(t)
	a.openSettings()
	tt := myui.NewTester(a.layout, 1180, 900)
	for _, text := range []string{"Sonnet 4.5", "GPT-5.1", "My Provider", "My Model"} {
		if !tt.HasText(text) {
			t.Fatalf("设置页缺少目录模型 %q：%v", text, tt.Texts())
		}
	}
	if !tt.HasText("未配置凭据") {
		t.Fatalf("未配置模型应显示提示：%v", tt.Texts())
	}
}

func TestSettingsCatalogSwitchUsesProviderResolver(t *testing.T) {
	a, _, c := newCatalogTestApp(t)
	a.openSettings()
	a.selectCatalogModel("openai", "gpt-5.1", "GPT-5.1")
	if c.models[c.model].ID != "gpt-5.1" {
		t.Fatalf("目录切换未生效：%+v", c.models[c.model])
	}
}

func TestSettingsCustomModelSaveEditTestDelete(t *testing.T) {
	a, _, _ := newCatalogTestApp(t)
	a.openSettings()
	a.addCustomModel()
	a.modelForm.ProviderID = "new-provider"
	a.modelForm.ProviderName = "New Provider"
	a.modelForm.BaseURL = "https://new.example/v1"
	a.modelForm.API = "openai-completions"
	a.modelForm.APIKey = "secret"
	a.modelForm.ModelID = "new-model"
	a.modelForm.ModelName = "New Model"
	a.modelForm.ContextWindow = "64000"
	a.modelForm.MaxTokens = "4096"
	a.modelForm.Reasoning = true
	a.saveCustomModel(false)
	if a.modelFormOpen {
		t.Fatal("保存成功后应关闭表单")
	}
	tt := myui.NewTester(a.layout, 1180, 900)
	if !tt.HasText("New Provider") || !tt.HasText("New Model") {
		t.Fatalf("保存后目录未刷新：%v", tt.Texts())
	}

	a.editCustomModel("new-provider", "new-model")
	if !a.modelFormOpen || !a.modelForm.Editing || a.modelForm.ModelName != "New Model" {
		t.Fatalf("编辑未预填表单：%+v", a.modelForm)
	}
	if a.modelForm.APIKey != "" || !a.modelForm.HasAPIKey {
		t.Fatalf("编辑时 API key 不应回填：%+v", a.modelForm)
	}

	a.testCustomModel("new-provider", "new-model")
	tt = myui.NewTester(a.layout, 1180, 900)
	if !tt.HasText("连接成功") {
		t.Fatalf("测试结果未显示：%v", tt.Texts())
	}

	var asked mygo.MessageOptions
	a.confirmMessage = func(options mygo.MessageOptions) (mygo.MessageResult, error) {
		asked = options
		return mygo.MessageResult{Button: 1}, nil
	}
	a.deleteCustomProvider("new-provider")
	if len(asked.Buttons) != 2 || asked.Buttons[1] != "删除" {
		t.Fatalf("删除确认按钮不符：%+v", asked.Buttons)
	}
	tt = myui.NewTester(a.layout, 1180, 900)
	if tt.HasText("New Provider") {
		t.Fatalf("删除后目录仍显示供应商：%v", tt.Texts())
	}
}

func TestStaleModelCatalogResponseDoesNotOverwriteNewer(t *testing.T) {
	a := &app{}
	oldGen := a.nextModelCatalogGen()
	newGen := a.nextModelCatalogGen()
	a.applyModelCatalog(oldGen, session.ModelCatalog{
		Models: []session.ModelInfo{{Provider: "old", ID: "old-model", Name: "Old", Configured: true}},
	}, nil)
	if a.modelCatalogLoaded {
		t.Fatal("过期目录响应不应生效")
	}
	a.applyModelCatalog(newGen, session.ModelCatalog{
		Models: []session.ModelInfo{{Provider: "new", ID: "new-model", Name: "New", Configured: true}},
	}, nil)
	catalog := a.effectiveCatalog()
	if len(catalog.Models) != 1 || catalog.Models[0].Provider != "new" {
		t.Fatalf("新目录未生效：%+v", catalog.Models)
	}
}

func TestSettingsCurrentModelTestAction(t *testing.T) {
	a, _, _ := newCatalogTestApp(t)
	a.openSettings()
	tt := myui.NewTester(a.layout, 1180, 900)
	if err := tt.Click("测试当前模型"); err != nil {
		t.Fatalf("点击测试当前模型：%v", err)
	}
	result := a.modelTestResults["anthropic/claude-sonnet-4-5"]
	if !result.OK || result.Message != "连接成功" {
		t.Fatalf("当前模型测试结果不符：%+v", result)
	}
	tt = myui.NewTester(a.layout, 1180, 900)
	if !tt.HasText("连接成功") {
		t.Fatalf("设置页未显示当前模型测试结果：%v", tt.Texts())
	}
}

func TestDeleteCurrentCustomProviderIsBlocked(t *testing.T) {
	a, _, c := newCatalogTestApp(t)
	c.models = append(c.models, session.Model{Provider: "my-provider", ID: "my-model", Name: "My Model"})
	c.model = 2
	a.openSettings()
	a.confirmMessage = func(mygo.MessageOptions) (mygo.MessageResult, error) {
		t.Fatal("当前供应商不应弹出删除确认")
		return mygo.MessageResult{}, nil
	}
	a.deleteCustomProvider("my-provider")
	if !strings.Contains(a.modelCatalogError, "正在使用") {
		t.Fatalf("应提示当前供应商不能删除：%q", a.modelCatalogError)
	}
	catalog := a.effectiveCatalog()
	found := false
	for _, provider := range catalog.Custom {
		if provider.ID == "my-provider" {
			found = true
		}
	}
	if !found {
		t.Fatalf("当前供应商被误删：%+v", catalog.Custom)
	}
}

func TestAddModelToExistingProviderPrefillsProvider(t *testing.T) {
	a, _, _ := newCatalogTestApp(t)
	a.openSettings()
	a.addCustomModelTo("my-provider")
	if !a.modelFormOpen || a.modelForm.ProviderID != "my-provider" ||
		a.modelForm.ProviderName != "My Provider" || a.modelForm.ModelID != "" ||
		!a.modelForm.HasAPIKey {
		t.Fatalf("添加模型应预填供应商且清空模型：%+v", a.modelForm)
	}
}

func TestDeleteUnusedProviderClearsStaleSessionModels(t *testing.T) {
	a, _, c := newCatalogTestApp(t)
	c.models = append(c.models, session.Model{Provider: "my-provider", ID: "my-model", Name: "My Model"})
	a.openSettings()
	a.confirmMessage = func(mygo.MessageOptions) (mygo.MessageResult, error) {
		return mygo.MessageResult{Button: 1}, nil
	}
	a.deleteCustomProvider("my-provider")
	for _, model := range c.models {
		if model.Provider == "my-provider" {
			t.Fatalf("删除后会话仍保留该供应商模型：%+v", c.models)
		}
	}
	if c.model < 0 || c.model >= len(c.models) {
		t.Fatalf("删除后当前模型下标越界：%d/%d", c.model, len(c.models))
	}
}
