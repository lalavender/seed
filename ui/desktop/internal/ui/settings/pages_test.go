package settings

import (
	"testing"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

func testView(category int) (View, *string, *[]string) {
	chosen := ""
	thinking := []string{}
	query := ""
	filter := ""
	return View{
		Palette: components.NewPalette(myui.LightTheme()),
		State:   State{Category: category, Font: "system-ui"},
		Catalog: []CatalogModel{
			{Name: "Alpha", Provider: "p", ProviderName: "P", ID: "alpha", Thinking: "medium", Current: true, Configured: true},
			{Name: "Beta", Provider: "p", ProviderName: "P", ID: "beta", Thinking: "off", Configured: true},
		},
		Providers:     []CatalogProvider{{ID: "p", Name: "P", Count: 2}},
		CatalogQuery:  &query,
		CatalogFilter: &filter,
		CatalogList:   &myui.ListState{},
		OnModel: func(provider, id, name string) {
			chosen = provider + "/" + id + "/" + name
		},
		OnThinking: func(provider, id, level string) { thinking = append(thinking, provider+"/"+id+"/"+level) },
		Version:    "0.1.4",
		Platform:   "macOS · arm64",
		ConfigPath: "~/settings.json",
	}, &chosen, &thinking
}

func TestModelPageSwitchesModelAndThinking(t *testing.T) {
	v, chosen, thinking := testView(1)
	tt := myui.NewTester(func(c *myui.Context) {
		Page(c, v)
	}, 900, 760)
	if !tt.HasText("Alpha") || !tt.HasText("当前会话") {
		t.Fatalf("模型页缺少当前模型：%v", tt.Texts())
	}
	if err := tt.Click("Beta"); err != nil {
		t.Fatalf("切换模型：%v", err)
	}
	if *chosen != "p/beta/Beta" {
		t.Fatalf("切换模型 = %q", *chosen)
	}
	if err := tt.Click("思考强度 off"); err != nil {
		t.Fatalf("打开思考菜单：%v", err)
	}
	if err := tt.ChooseMenuItem("high"); err != nil {
		t.Fatalf("选择思考强度：%v", err)
	}
	if len(*thinking) != 1 || (*thinking)[0] != "p/beta/high" {
		t.Fatalf("思考强度回调 = %v", *thinking)
	}
}

func TestCatalogFiltersBySearchAndProvider(t *testing.T) {
	chosen := ""
	query := "beta"
	filter := ""
	v := View{
		Palette: components.NewPalette(myui.LightTheme()),
		State:   State{Category: 1, Font: "Builtin"},
		Catalog: []CatalogModel{
			{Name: "Alpha", Provider: "p", ProviderName: "P", ID: "alpha", Configured: true},
			{Name: "Beta", Provider: "q", ProviderName: "Q", ID: "beta", Configured: true},
			{Name: "Hidden", Provider: "q", ProviderName: "Q", ID: "hidden"},
		},
		Providers: []CatalogProvider{
			{ID: "p", Name: "P", Count: 1},
			{ID: "q", Name: "Q", Count: 2},
		},
		CatalogQuery:  &query,
		CatalogFilter: &filter,
		CatalogList:   &myui.ListState{},
		OnModel: func(provider, id, name string) {
			chosen = provider + "/" + id
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Page(c, v)
	}, 900, 760)
	if tt.HasText("Alpha") {
		t.Fatalf("搜索应过滤 Alpha：%v", tt.Texts())
	}
	if !tt.HasText("Beta") {
		t.Fatalf("搜索应保留 Beta：%v", tt.Texts())
	}
	if tt.HasText("未配置凭据") {
		t.Fatalf("过滤后不应显示未匹配模型：%v", tt.Texts())
	}

	query = ""
	filter = "q"
	tt = myui.NewTester(func(c *myui.Context) {
		Page(c, v)
	}, 900, 760)
	if tt.HasText("Alpha") || !tt.HasText("Beta") || !tt.HasText("Hidden") {
		t.Fatalf("供应商过滤不符：%v", tt.Texts())
	}
	if !tt.HasText("未配置凭据") {
		t.Fatalf("未配置凭据的模型应显示提示：%v", tt.Texts())
	}
	if err := tt.Click("Hidden"); err != nil {
		t.Fatalf("点击未配置模型不应报错：%v", err)
	}
	if chosen != "" {
		t.Fatalf("未配置模型不应触发切换：%q", chosen)
	}
	if err := tt.Click("Beta"); err != nil {
		t.Fatalf("点击已配置模型：%v", err)
	}
	if chosen != "q/beta" {
		t.Fatalf("已配置模型切换 = %q", chosen)
	}
}

func TestCatalogProviderMenuFilters(t *testing.T) {
	query := ""
	filter := ""
	v := View{
		Palette: components.NewPalette(myui.LightTheme()),
		State:   State{Category: 1, Font: "Builtin"},
		Catalog: []CatalogModel{
			{Name: "Alpha", Provider: "p", ProviderName: "P", ID: "alpha", Configured: true},
			{Name: "Beta", Provider: "q", ProviderName: "Q", ID: "beta", Configured: true},
			{Name: "Gamma", Provider: "q", ProviderName: "Q", ID: "gamma", Configured: true},
		},
		Providers: []CatalogProvider{
			{ID: "p", Name: "P", Count: 1},
			{ID: "q", Name: "Q", Count: 2},
		},
		CatalogQuery:  &query,
		CatalogFilter: &filter,
		CatalogList:   &myui.ListState{},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Page(c, v)
	}, 900, 760)
	if err := tt.Click("全部 · 3"); err != nil {
		t.Fatalf("打开供应商菜单：%v", err)
	}
	if err := tt.ChooseMenuItem("Q · 2"); err != nil {
		t.Fatalf("选择供应商：%v", err)
	}
	if filter != "q" {
		t.Fatalf("供应商筛选 = %q", filter)
	}
	if !tt.HasText("Beta") || tt.HasText("Alpha") {
		t.Fatalf("供应商菜单未过滤模型：%v", tt.Texts())
	}
}

func TestCustomFormCallbacksAndEditPrefill(t *testing.T) {
	form := &CustomForm{
		ProviderID:    "my-provider",
		ProviderName:  "My Provider",
		BaseURL:       "https://example.com/v1",
		API:           "openai-completions",
		ModelID:       "my-model",
		ModelName:     "My Model",
		ContextWindow: "128000",
		MaxTokens:     "8192",
		Editing:       true,
		HasAPIKey:     true,
	}
	saved := []bool{}
	cancelled := false
	savedName := ""
	v := View{
		Palette:    components.NewPalette(myui.LightTheme()),
		State:      State{Category: 1, Font: "Builtin"},
		CustomForm: form,
		OnSaveCustom: func(test bool) {
			saved = append(saved, test)
			savedName = form.ModelName
		},
		OnCancelCustom: func() { cancelled = true },
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Page(c, v)
	}, 900, 900)
	if !tt.HasText("编辑自定义模型") || !tt.HasText("已保存，留空不修改") {
		t.Fatalf("编辑表单未预填或缺少 key 提示：%v", tt.Texts())
	}
	if err := tt.Click("保存"); err != nil {
		t.Fatalf("点击保存：%v", err)
	}
	if err := tt.Click("保存并测试"); err != nil {
		t.Fatalf("点击保存并测试：%v", err)
	}
	if err := tt.Click("取消"); err != nil {
		t.Fatalf("点击取消：%v", err)
	}
	if len(saved) != 2 || saved[0] || !saved[1] {
		t.Fatalf("保存回调 = %v", saved)
	}
	if savedName != "My Model" {
		t.Fatalf("表单预填未绑定：%q", savedName)
	}
	if !cancelled {
		t.Fatal("取消回调未触发")
	}
}

func TestAboutPageShowsVersionAndLinks(t *testing.T) {
	v, _, _ := testView(2)
	tt := myui.NewTester(func(c *myui.Context) {
		Page(c, v)
	}, 900, 760)
	for _, text := range []string{"v0.1.4", "macOS · arm64", "~/settings.json", "GitHub 仓库", "发布记录"} {
		if !tt.HasText(text) {
			t.Fatalf("关于页缺少 %q：%v", text, tt.Texts())
		}
	}
}

func TestPageClampsCategory(t *testing.T) {
	v, _, _ := testView(99)
	tt := myui.NewTester(func(c *myui.Context) {
		Page(c, v)
	}, 900, 760)
	if !tt.HasText("界面字体与阅读外观。") {
		t.Fatalf("越界分类未回落到通用页：%v", tt.Texts())
	}
}
