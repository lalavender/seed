// Package settings 渲染设置页并保存其开关与分类状态。
package settings

import (
	"sort"
	"strconv"
	"strings"

	"github.com/egoist/mygo"
	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components"
)

// Category 是设置页左侧的一个分类。
type Category struct {
	Name string
	Icon *myui.SVG
}

// Categories 是设置页的分类，后续在此追加。
var Categories = []Category{
	{"通用", iconSettings},
	{"模型", iconModel},
	{"关于", iconInfo},
}

// State 是设置页的打开状态、当前分类与界面字体。
type State struct {
	Open      bool
	Category  int
	Font      string
	FontQuery string
}

// OpenPage 打开设置页。
func (s *State) OpenPage() {
	s.Open = true
	s.FontQuery = ""
}

// Close 关闭设置页。
func (s *State) Close() { s.Open = false }

// Select 切换分类，越界时忽略。
func (s *State) Select(index int) {
	if index >= 0 && index < len(Categories) {
		s.Category = index
	}
}

// SetFont 记录界面字体。
func (s *State) SetFont(name string) { s.Font = name }

// CatalogModel 是模型浏览区的一行。
type CatalogModel struct {
	Provider      string
	ProviderName  string
	ID            string
	Name          string
	API           string
	ContextWindow int
	MaxTokens     int
	Reasoning     bool
	Configured    bool
	BuiltIn       bool
	Current       bool
	Thinking      string
}

// CatalogProvider 是供应商筛选菜单的一项。
type CatalogProvider struct {
	ID    string
	Name  string
	Count int
}

// CustomForm 是添加或编辑自定义模型时的表单状态；由 app 持有。
type CustomForm struct {
	ProviderID    string
	ProviderName  string
	BaseURL       string
	API           string
	APIKey        string
	ModelID       string
	ModelName     string
	ContextWindow string
	MaxTokens     string
	Reasoning     bool
	Editing       bool
	HasAPIKey     bool
}

// CustomAPIs 是自定义供应商可选的线路协议。
var CustomAPIs = []string{
	"openai-completions",
	"openai-responses",
	"anthropic-messages",
	"google-generative-ai",
	"mistral-conversations",
}

// View 是渲染设置页所需的数据与动作。
type View struct {
	Palette        components.Palette
	State          State
	BuiltinFonts   []string
	SystemFonts    []string
	OnClose        func()
	OnSelect       func(index int)
	FontQuery      *string
	SystemFontList *myui.ListState
	OnFont         func(name string)

	Version    string
	Platform   string
	ConfigPath string

	Catalog        []CatalogModel
	Providers      []CatalogProvider
	CatalogLoading bool
	CatalogError   string
	CatalogQuery   *string
	CatalogFilter  *string
	CatalogList    *myui.ListState
	OnModel        func(provider, id, name string)
	OnThinking     func(provider, id, level string)

	Custom         []session.CustomProviderInfo
	CustomTesting  map[string]bool
	CustomResults  map[string]session.ModelTestResult
	CustomForm     *CustomForm
	FormBusy       bool
	FormTesting    bool
	FormError      string
	FormResult     *session.ModelTestResult
	OnAddCustom    func()
	OnAddModel     func(providerID string)
	OnEditCustom   func(providerID, modelID string)
	OnSaveCustom   func(test bool)
	OnCancelCustom func()
	OnDeleteCustom func(providerID string)
	OnTestCustom   func(providerID, modelID string)
}

var (
	iconBack     = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M19 12H5M11 18l-6-6 6-6"/></svg>`))
	iconSettings = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1-1.6 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.6-1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.6 1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>`))
	iconModel    = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M12 3l7 4v10l-7 4-7-4V7z"/><circle cx="12" cy="12" r="2" fill="currentColor" stroke="none"/></svg>`))
	iconFont     = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20l7-16h2l7 16"/><path d="M7.5 14h9"/></svg>`))
	iconInfo     = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v6"/><path d="M12 7h.01"/></svg>`))
)

// Page 渲染整页设置：左侧分类导航，右侧分类内容。
func Page(c *myui.Context, v View) {
	if v.State.Category < 0 || v.State.Category >= len(Categories) {
		v.State.Category = 0
	}
	p := v.Palette
	myui.Row(c).Fill().Padding(5).Gap(5).Background(p.Frame()).Font(v.State.Font).Children(func() {
		nav(c, v)
		myui.Column(c).Grow(1).FillHeight().
			Background(p.Background()).Radius(12).Border(1, p.Border()).Children(func() {
			body(c, v)
		})
	})
}

// nav 是设置页左侧导航：返回按钮与分类列表。
func nav(c *myui.Context, v View) {
	p := v.Palette
	myui.Column(c).Width(220).FillHeight().Background(p.Sidebar()).
		Radius(12).Border(1, p.Border()).Padding(8, 8).Gap(2).Children(func() {
		myui.Row(c).Padding(4, 6, 6, 6).Children(func() {
			components.BrandLockup(c, p, 22, "")
		})
		back := myui.ButtonBase(c).FillWidth().Padding(6, 8).Radius(6).Label("返回")
		if back.Hovered() {
			back.Background(p.RowHover())
		}
		back.Children(func() {
			myui.Row(c).FillWidth().Gap(8).AlignItems(myui.Center).Children(func() {
				myui.Icon(c, iconBack).FontSize(13).TextColor(p.Muted())
				myui.Text(c, "返回").FontSize(13).Grow(1)
			})
		})
		back.OnClick(v.OnClose)
		myui.Box(c).Height(1).FillWidth().Background(p.Border()).MarginY(6)
		myui.Row(c).Padding(6, 6, 2, 6).Children(func() {
			micro(c, "设置", p.Muted())
		})
		for i, category := range Categories {
			navItem(c, v, i, category)
		}
		myui.Spacer(c)
		myui.Box(c).Height(1).FillWidth().Background(p.Border()).MarginY(6)
		myui.Row(c).Padding(6, 8, 4, 8).Gap(6).AlignItems(myui.Center).Children(func() {
			components.Micro(c, "版本", p.Muted())
			components.Mono(c, displayVersion(v.Version), 9, p.Muted())
		})
	})
}

// navItem 渲染一个分类项，选中项使用高亮背景。
func navItem(c *myui.Context, v View, index int, category Category) {
	p := v.Palette
	selected := index == v.State.Category
	item := myui.ButtonBase(c).FillWidth().Padding(6, 8).Radius(6).Label(category.Name)
	if selected {
		item.Background(p.Selection())
	} else if item.Hovered() {
		item.Background(p.RowHover())
	}
	item.Children(func() {
		myui.Row(c).FillWidth().Gap(8).AlignItems(myui.Center).Children(func() {
			color := p.Muted()
			if selected {
				color = p.AccentInk()
			}
			myui.Icon(c, category.Icon).FontSize(14).TextColor(color)
			myui.Text(c, category.Name).FontSize(13).Grow(1)
		})
	})
	item.OnClick(func() {
		v.OnSelect(index)
	})
}

// body 渲染右侧内容：通用、模型与关于。
func body(c *myui.Context, v View) {
	p := v.Palette
	category := Categories[v.State.Category]
	title, subtitle := pageCopy(category.Name)
	myui.Scroll(c).Grow(1).Children(func() {
		myui.Column(c).MaxWidth(860).FillWidth().AlignSelf(myui.Center).Padding(28, 32).Gap(18).Children(func() {
			myui.Column(c).Gap(4).Children(func() {
				myui.Text(c, title).FontSize(20).FontWeight(700).TextColor(p.Text())
				myui.Text(c, subtitle).FontSize(12.5).TextColor(p.Muted())
			})
			switch v.State.Category {
			case 0:
				generalSection(c, v)
			case 1:
				modelSection(c, v)
			case 2:
				aboutSection(c, v)
			}
		})
	})
}

// pageCopy 返回分类页面的标题与说明。
func pageCopy(name string) (title, subtitle string) {
	switch name {
	case "模型":
		return "模型", "浏览内置与自定义模型，切换当前会话并记住思考强度。"
	case "关于":
		return "关于", "版本、运行环境与项目链接。"
	default:
		return "通用", "界面字体与阅读外观。"
	}
}

// generalSection 是通用分类的外观设置：界面字体选择与预览。
func generalSection(c *myui.Context, v View) {
	p := v.Palette
	card := myui.Column(c).FillWidth().Padding(16, 18).Gap(12).
		Background(p.Surface()).Radius(10).Border(1, p.Border())
	card.Children(func() {
		myui.Column(c).Gap(4).Children(func() {
			myui.Text(c, "界面字体").FontSize(13).FontWeight(600).TextColor(p.Text())
			myui.Text(c, "选择本机安装或应用内置的字体，立即应用到整个界面。").FontSize(12.5).
				TextColor(p.Muted())
		})
		fontPicker(c, v)
		preview := myui.Column(c).FillWidth().Padding(12).Gap(4).
			Background(p.Background()).Radius(8).Border(1, p.Border())
		preview.Children(func() {
			myui.Text(c, "分析代码、修复测试，或者直接问这个仓库。").FontSize(14.5).
				TextColor(p.Text())
			myui.Text(c, "Aa 0123 · 会话与项目 · my-pi").FontSize(12).
				TextColor(p.Muted())
		})
	})
}

// fontPicker 把内置字体与系统字体分开展示；系统字体可搜索并滚动选择。
func fontPicker(c *myui.Context, v View) {
	p := v.Palette
	myui.Column(c).Gap(10).Children(func() {
		myui.Row(c).Gap(6).AlignItems(myui.Center).Children(func() {
			myui.Icon(c, iconFont).FontSize(13).TextColor(p.AccentInk())
			myui.Text(c, "当前字体").FontSize(11.5).TextColor(p.Muted())
			myui.Text(c, displayFont(v.State.Font)).Font(v.State.Font).FontSize(12.5).
				TextColor(p.Text()).SingleLine().Grow(1)
		})
		if len(v.BuiltinFonts) > 0 {
			fontGroup(c, v, "内置字体", v.BuiltinFonts)
		}
		if len(v.SystemFonts) > 0 {
			fontGroup(c, v, "系统字体", nil)
			fontSearch(c, v)
			fontList(c, v)
		}
	})
}

// fontGroup 渲染内置字体的一排选择按钮；names 为空时只渲染分组标题。
func fontGroup(c *myui.Context, v View, title string, names []string) {
	p := v.Palette
	myui.Text(c, title).FontSize(12.5).FontWeight(600).TextColor(p.Text())
	if len(names) == 0 {
		return
	}
	myui.Row(c).FillWidth().Gap(6).Clip().Children(func() {
		for _, name := range names {
			chip := myui.ButtonBase(c).Padding(5, 10).Radius(7).
				Label(name).Border(1, p.Border()).Background(p.Background())
			if name == v.State.Font {
				chip.Background(p.Selection())
			} else if chip.Hovered() {
				chip.Background(p.RowHover())
			}
			chip.Children(func() {
				myui.Text(c, name).Font(name).FontSize(12).TextColor(p.Text()).SingleLine()
			})
			chip.OnClick(func() {
				v.OnFont(name)
			})
		}
	})
}

// fontSearch 是系统字体列表上方的搜索框。
func fontSearch(c *myui.Context, v View) {
	if v.FontQuery == nil {
		return
	}
	p := v.Palette
	myui.Row(c).FillWidth().Gap(6).AlignItems(myui.Center).Padding(4, 6).
		Radius(7).Background(p.Background()).Border(1, p.Border()).Children(func() {
		myui.Icon(c, components.IconSearch).FontSize(11).TextColor(p.Muted())
		myui.TextInputBase(c, v.FontQuery).Grow(1).FontSize(11.5).
			Placeholder("搜索系统字体").PlaceholderColor(p.Muted()).
			CaretColor(p.AccentInk()).SelectionColor(p.Selection())
		if *v.FontQuery != "" {
			clear := components.IconButton(c, p, components.IconClose, "清除搜索", 16)
			if clear.Clicked() {
				*v.FontQuery = ""
			}
		}
	})
}

// fontList 是过滤后的系统字体列表，当前字体带高亮。
func fontList(c *myui.Context, v View) {
	p := v.Palette
	query := ""
	if v.FontQuery != nil {
		query = strings.ToLower(strings.TrimSpace(*v.FontQuery))
	}
	rows := make([]string, 0, len(v.SystemFonts))
	for _, name := range v.SystemFonts {
		if query == "" || strings.Contains(strings.ToLower(name), query) {
			rows = append(rows, name)
		}
	}
	if len(rows) == 0 {
		myui.Text(c, "没有匹配的字体").FontSize(12).TextColor(p.Muted())
		return
	}
	if v.SystemFontList != nil {
		v.SystemFontList.Key = func(i int) any { return rows[i] }
	}
	visible := min(len(rows), 6)
	myui.List(c, v.SystemFontList, len(rows), func(i int) {
		fontRow(c, v, rows[i])
	}).Height(float32(visible) * 30).Clip()
}

// fontRow 是一行系统字体；字体名用它自身的字体显示。
func fontRow(c *myui.Context, v View, name string) {
	p := v.Palette
	row := myui.ButtonBase(c).FillWidth().Height(30).Padding(0, 10).Radius(6).Label(name)
	if name == v.State.Font {
		row.Background(p.Selection())
	} else if row.Hovered() {
		row.Background(p.RowHover())
	}
	row.Children(func() {
		myui.Row(c).FillWidth().Gap(8).AlignItems(myui.Center).Children(func() {
			myui.Text(c, name).Font(name).FontSize(12.5).TextColor(p.Text()).
				SingleLine().Grow(1)
			if name == v.State.Font {
				components.Micro(c, "当前", p.AccentInk())
			}
		})
	})
	row.OnClick(func() {
		v.OnFont(name)
	})
}

// modelSection 是模型页：当前模型卡片、模型目录浏览器与自定义供应商。
func modelSection(c *myui.Context, v View) {
	p := v.Palette
	if v.CatalogLoading && len(v.Catalog) == 0 {
		stateCard(c, p, "正在加载模型目录", "读取内置模型与自定义供应商…")
	}
	if v.CatalogError != "" {
		noticeCard(c, p, v.CatalogError)
	}
	if len(v.Catalog) == 0 {
		if !v.CatalogLoading {
			stateCard(c, p, "还没有可用模型", "连接会话后，内置与自定义模型会显示在这里。")
		}
	} else {
		if current, ok := currentCatalogModel(v.Catalog); ok {
			currentModelCard(c, v, current)
		}
		catalogBrowser(c, v)
	}
	customSection(c, v)
}

// stateCard 是模型页的加载或空状态。
func stateCard(c *myui.Context, p components.Palette, title, hint string) {
	card := myui.Column(c).FillWidth().Padding(18, 20).Gap(6).
		Background(p.Surface()).Radius(10).Border(1, p.Border())
	card.Children(func() {
		myui.Text(c, title).FontSize(13).FontWeight(600).TextColor(p.Text())
		myui.Text(c, hint).FontSize(12).TextColor(p.Muted())
	})
}

// noticeCard 显示模型目录读取错误，同时保留已加载的模型。
func noticeCard(c *myui.Context, p components.Palette, message string) {
	card := myui.Row(c).FillWidth().Padding(10, 12).Gap(8).AlignItems(myui.Center).
		Background(p.Surface()).Radius(8).Border(1, p.Danger().Alpha(0.45))
	card.Children(func() {
		myui.Text(c, message).FontSize(12).TextColor(p.Danger()).Grow(1)
	})
}

// currentCatalogModel 返回目录里标记为当前会话的模型。
func currentCatalogModel(models []CatalogModel) (CatalogModel, bool) {
	for _, model := range models {
		if model.Current {
			return model, true
		}
	}
	return CatalogModel{}, false
}

// catalogBrowser 是可按供应商与关键词过滤的模型列表。
func catalogBrowser(c *myui.Context, v View) {
	p := v.Palette
	myui.Column(c).Gap(6).Children(func() {
		myui.Text(c, "浏览模型").FontSize(13).FontWeight(600).TextColor(p.Text())
		myui.Text(c, "已配置的模型可直接切换当前会话；未配置的模型只展示。").
			FontSize(12).TextColor(p.Muted())
	})
	providers, total := catalogProviders(v)
	myui.Row(c).FillWidth().Gap(8).AlignItems(myui.Center).Children(func() {
		catalogSearch(c, v)
		providerFilter(c, v, providers, total)
	})
	rows := filteredCatalog(v)
	if len(rows) == 0 {
		myui.Text(c, "没有匹配的模型").FontSize(12).TextColor(p.Muted())
		return
	}
	if v.CatalogList != nil {
		v.CatalogList.Key = func(i int) any { return rows[i].Provider + "/" + rows[i].ID }
	}
	visible := min(len(rows), 6)
	myui.List(c, v.CatalogList, len(rows), func(i int) {
		catalogModelRow(c, v, rows[i])
	}).Height(float32(visible) * 56).Clip()
}

// catalogSearch 是模型目录的关键词搜索框。
func catalogSearch(c *myui.Context, v View) {
	if v.CatalogQuery == nil {
		return
	}
	p := v.Palette
	myui.Row(c).Grow(1).Gap(6).AlignItems(myui.Center).Padding(4, 6).
		Radius(7).Background(p.Background()).Border(1, p.Border()).Children(func() {
		myui.Icon(c, components.IconSearch).FontSize(11).TextColor(p.Muted())
		myui.TextInputBase(c, v.CatalogQuery).Grow(1).FontSize(11.5).
			Placeholder("搜索模型名称或 ID").PlaceholderColor(p.Muted()).
			CaretColor(p.AccentInk()).SelectionColor(p.Selection())
		if *v.CatalogQuery != "" {
			clear := components.IconButton(c, p, components.IconClose, "清除模型搜索", 16)
			if clear.Clicked() {
				*v.CatalogQuery = ""
			}
		}
	})
}

// providerFilter 是供应商筛选菜单按钮，显示供应商名称与模型数量。
func providerFilter(c *myui.Context, v View, providers []CatalogProvider, total int) {
	if v.CatalogFilter == nil {
		return
	}
	p := v.Palette
	label := "全部 · " + strconv.Itoa(total)
	for _, provider := range providers {
		if provider.ID == *v.CatalogFilter {
			label = provider.Name + " · " + strconv.Itoa(provider.Count)
			break
		}
	}
	btn := myui.ButtonBase(c).Padding(5, 10).Radius(7).Label(label).
		Border(1, p.Border()).Background(p.Background())
	if btn.Hovered() {
		btn.Background(p.RowHover())
	}
	btn.Children(func() {
		myui.Row(c).Gap(6).AlignItems(myui.Center).Children(func() {
			myui.Text(c, label).FontSize(12).TextColor(p.Text()).SingleLine()
			myui.Icon(c, components.IconChevronDown).FontSize(9).TextColor(p.Muted())
		})
	})
	btn.Menu(func(menu *myui.Menu) {
		item := menu.Item("全部 · " + strconv.Itoa(total))
		item.Radio(*v.CatalogFilter == "")
		if item.Chosen() {
			*v.CatalogFilter = ""
		}
		for _, provider := range providers {
			item := menu.Item(provider.Name + " · " + strconv.Itoa(provider.Count))
			item.Radio(*v.CatalogFilter == provider.ID)
			if item.Chosen() {
				*v.CatalogFilter = provider.ID
			}
		}
	})
}

// catalogProviders 汇总供应商数量；目录缺供应商列表时按模型反推。
func catalogProviders(v View) ([]CatalogProvider, int) {
	counts := map[string]int{}
	for _, model := range v.Catalog {
		counts[model.Provider]++
	}
	seen := map[string]bool{}
	providers := make([]CatalogProvider, 0, len(counts))
	for _, info := range v.Providers {
		count := counts[info.ID]
		if count == 0 || seen[info.ID] {
			continue
		}
		name := info.Name
		if name == "" {
			name = info.ID
		}
		providers = append(providers, CatalogProvider{ID: info.ID, Name: name, Count: count})
		seen[info.ID] = true
	}
	for _, model := range v.Catalog {
		if seen[model.Provider] {
			continue
		}
		name := model.ProviderName
		if name == "" {
			name = model.Provider
		}
		providers = append(providers, CatalogProvider{ID: model.Provider, Name: name, Count: counts[model.Provider]})
		seen[model.Provider] = true
	}
	return providers, len(v.Catalog)
}

// filteredCatalog 按供应商与搜索词过滤，并把当前模型排在最前。
func filteredCatalog(v View) []CatalogModel {
	query := ""
	if v.CatalogQuery != nil {
		query = strings.ToLower(strings.TrimSpace(*v.CatalogQuery))
	}
	filter := ""
	if v.CatalogFilter != nil {
		filter = *v.CatalogFilter
	}
	rows := make([]CatalogModel, 0, len(v.Catalog))
	for _, model := range v.Catalog {
		if filter != "" && model.Provider != filter {
			continue
		}
		if query != "" && !strings.Contains(strings.ToLower(model.Name), query) &&
			!strings.Contains(strings.ToLower(model.ID), query) {
			continue
		}
		rows = append(rows, model)
	}
	sort.SliceStable(rows, func(i, j int) bool { return rows[i].Current && !rows[j].Current })
	return rows
}

// catalogModelRow 是模型目录的一行；未配置凭据的模型只展示，不触发切换。
func catalogModelRow(c *myui.Context, v View, model CatalogModel) {
	p := v.Palette
	row := myui.ButtonBase(c).FillWidth().Height(56).Padding(0, 10).Radius(8).Label(model.Name)
	if !model.Configured {
		row.Disabled(true)
	}
	switch {
	case model.Current:
		row.Background(p.Selection())
	case row.Hovered() && model.Configured:
		row.Background(p.RowHover())
	}
	row.Children(func() {
		myui.Row(c).FillWidth().Gap(10).AlignItems(myui.Center).Children(func() {
			color := p.Muted()
			if model.Configured {
				color = p.AccentInk()
			}
			myui.Icon(c, iconModel).FontSize(14).TextColor(color)
			myui.Column(c).Grow(1).Gap(1).Children(func() {
				myui.Row(c).Gap(6).AlignItems(myui.Center).Children(func() {
					myui.Text(c, model.Name).FontSize(13).TextColor(p.Text()).SingleLine()
					if model.Current {
						components.Micro(c, "当前", p.AccentInk())
					}
					if !model.Configured {
						components.Micro(c, "未配置凭据", p.Danger())
					} else if !model.Current {
						components.Micro(c, "已配置", p.Muted())
					}
					if model.Reasoning {
						components.Micro(c, "推理", p.Muted())
					}
				})
				components.Mono(c, model.Provider+" / "+model.ID+" · "+contextLabel(model.ContextWindow), 9.5, p.Muted()).
					SingleLine()
			})
			if model.Configured && v.OnThinking != nil {
				thinkingMenuButton(c, v, model.Provider, model.ID, model.Thinking)
			}
		})
	})
	if model.Configured && !model.Current {
		row.OnClick(func() {
			v.OnModel(model.Provider, model.ID, model.Name)
		})
	}
}

// contextLabel 把上下文窗口格式化为易读的容量。
func contextLabel(tokens int) string {
	switch {
	case tokens >= 1000000:
		return strconv.Itoa(tokens/1000000) + "M 上下文"
	case tokens >= 1000:
		return strconv.Itoa(tokens/1000) + "K 上下文"
	case tokens > 0:
		return strconv.Itoa(tokens) + " 上下文"
	default:
		return "上下文未知"
	}
}

// currentModelCard 是当前会话模型的摘要卡片。
func currentModelCard(c *myui.Context, v View, model CatalogModel) {
	p := v.Palette
	card := myui.Column(c).FillWidth().Padding(16, 18).
		Background(p.Surface()).Radius(12).Border(1, p.Border())
	card.Children(func() {
		myui.Row(c).FillWidth().Gap(14).AlignItems(myui.Center).Children(func() {
			tile := myui.Box(c).Size(44, 44).Radius(12).
				Background(p.Accent().Alpha(0.12)).Center()
			tile.Children(func() {
				myui.Icon(c, iconModel).FontSize(20).TextColor(p.AccentInk())
			})
			myui.Column(c).Grow(1).Gap(2).Children(func() {
				myui.Row(c).Gap(8).AlignItems(myui.Center).Children(func() {
					myui.Text(c, model.Name).FontSize(16).FontWeight(650).TextColor(p.Text()).
						SingleLine()
					components.StatusInline(c, "当前会话", p.Success(), p)
				})
				components.Mono(c, model.Provider+" / "+model.ID+" · "+contextLabel(model.ContextWindow), 10, p.Muted()).
					SingleLine()
			})
			if v.OnThinking != nil {
				thinkingMenuButton(c, v, model.Provider, model.ID, model.Thinking)
			}
			if v.OnTestCustom != nil {
				key := model.Provider + "/" + model.ID
				testing := v.CustomTesting[key]
				test := myui.ButtonBase(c).Padding(4, 8).Radius(7).Label("测试当前模型")
				if testing {
					test.Disabled(true)
				} else if test.Hovered() {
					test.Background(p.RowHover())
				}
				test.Children(func() {
					label := "测试"
					if testing {
						label = "测试中…"
					}
					myui.Text(c, label).FontSize(11.5).TextColor(p.Text())
				})
				test.OnClick(func() {
					v.OnTestCustom(model.Provider, model.ID)
				})
			}
		})
		if v.OnTestCustom != nil {
			if result, ok := v.CustomResults[model.Provider+"/"+model.ID]; ok {
				testResultLine(c, p, result)
			}
		}
	})
}

// thinkingMenuButton 显示并修改某个模型记住的思考强度。
func thinkingMenuButton(c *myui.Context, v View, provider, id, level string) {
	p := v.Palette
	if level == "" {
		level = "off"
	}
	btn := myui.ButtonBase(c).Padding(4, 8).Radius(7).Label("思考强度 " + level)
	if btn.Hovered() {
		btn.Background(p.RowHover())
	}
	btn.Children(func() {
		myui.Row(c).Gap(5).AlignItems(myui.Center).Children(func() {
			components.Micro(c, "thinking", p.Muted())
			components.Mono(c, strings.ToUpper(level), 10, p.Text())
			myui.Icon(c, components.IconChevronDown).FontSize(9).TextColor(p.Muted())
		})
	})
	btn.Menu(func(menu *myui.Menu) {
		for _, option := range session.ThinkingLevels {
			item := menu.Item(option)
			item.Radio(option == level)
			if item.Chosen() {
				v.OnThinking(provider, id, option)
			}
		}
	})
}

// customSection 是自定义供应商列表与内联表单。
func customSection(c *myui.Context, v View) {
	p := v.Palette
	myui.Row(c).FillWidth().AlignItems(myui.Center).Gap(10).Children(func() {
		myui.Column(c).Grow(1).Gap(4).Children(func() {
			myui.Text(c, "自定义供应商").FontSize(13).FontWeight(600).TextColor(p.Text())
			myui.Text(c, "添加 OpenAI、Anthropic、Google 或 Mistral 兼容端点；凭据只保存在本机。").
				FontSize(12).TextColor(p.Muted())
		})
		add := myui.ButtonBase(c).Padding(5, 10).Radius(7).Label("添加自定义模型").
			Border(1, p.Border()).Background(p.Surface())
		if add.Hovered() {
			add.Background(p.RowHover())
		}
		add.Children(func() {
			myui.Row(c).Gap(5).AlignItems(myui.Center).Children(func() {
				myui.Icon(c, components.IconPlus).FontSize(11).TextColor(p.Text())
				myui.Text(c, "添加自定义模型").FontSize(12).TextColor(p.Text())
			})
		})
		add.OnClick(v.OnAddCustom)
	})
	if len(v.Custom) == 0 {
		myui.Column(c).FillWidth().Padding(14, 16).Gap(4).
			Background(p.Surface()).Radius(10).Border(1, p.Border()).Children(func() {
			myui.Text(c, "还没有自定义供应商").FontSize(12.5).FontWeight(600).TextColor(p.Text())
			myui.Text(c, "添加模型后，可以在这里测试连接或继续编辑。").FontSize(12).TextColor(p.Muted())
		})
	}
	for _, provider := range v.Custom {
		customProviderCard(c, v, provider)
	}
	if v.CustomForm != nil {
		customForm(c, v)
	}
}

// customProviderCard 列出一个自定义供应商及其模型。
func customProviderCard(c *myui.Context, v View, provider session.CustomProviderInfo) {
	p := v.Palette
	card := myui.Column(c).FillWidth().Background(p.Surface()).Radius(10).
		Border(1, p.Border())
	card.Children(func() {
		myui.Row(c).FillWidth().Padding(12, 14).Gap(10).AlignItems(myui.Center).Children(func() {
			myui.Column(c).Grow(1).Gap(2).Children(func() {
				myui.Row(c).Gap(6).AlignItems(myui.Center).Children(func() {
					myui.Text(c, provider.Name).FontSize(13).FontWeight(600).TextColor(p.Text()).
						SingleLine()
					components.Micro(c, provider.ID, p.Muted())
					if !provider.HasAPIKey {
						components.Micro(c, "未配置凭据", p.Danger())
					}
				})
				components.Mono(c, provider.BaseURL+" · "+provider.API+" · "+
					strconv.Itoa(len(provider.Models))+" 个模型", 9.5, p.Muted()).SingleLine()
			})
			if v.OnAddModel != nil {
				addModel := myui.ButtonBase(c).Padding(4, 8).Radius(6).Label("添加模型")
				if addModel.Hovered() {
					addModel.Background(p.RowHover())
				}
				addModel.Children(func() {
					myui.Text(c, "添加模型").FontSize(11.5).TextColor(p.Text())
				})
				addModel.OnClick(func() {
					v.OnAddModel(provider.ID)
				})
			}
			remove := myui.ButtonBase(c).Padding(4, 8).Radius(6).Label("删除")
			if remove.Hovered() {
				remove.Background(p.RowHover())
			}
			remove.Children(func() {
				myui.Text(c, "删除").FontSize(11.5).TextColor(p.Danger())
			})
			remove.OnClick(func() {
				v.OnDeleteCustom(provider.ID)
			})
		})
		if len(provider.Models) == 0 {
			myui.Row(c).FillWidth().Padding(12, 12).Children(func() {
				myui.Text(c, "这个供应商还没有模型").FontSize(12).TextColor(p.Muted())
			})
			return
		}
		for i, model := range provider.Models {
			if i > 0 {
				myui.Box(c).Height(1).FillWidth().Background(p.Border())
			}
			customModelRow(c, v, provider, model)
		}
	})
}

// customModelRow 是一个自定义模型：编辑、测试与最近一次测试结果。
func customModelRow(c *myui.Context, v View, provider session.CustomProviderInfo, model session.CustomModelInfo) {
	p := v.Palette
	key := provider.ID + "/" + model.ID
	testing := v.CustomTesting[key]
	result, hasResult := v.CustomResults[key]
	myui.Column(c).FillWidth().Padding(10, 14).Gap(4).Children(func() {
		myui.Row(c).FillWidth().Gap(10).AlignItems(myui.Center).Children(func() {
			myui.Column(c).Grow(1).Gap(1).Children(func() {
				myui.Row(c).Gap(6).AlignItems(myui.Center).Children(func() {
					myui.Text(c, model.Name).FontSize(12.5).TextColor(p.Text()).SingleLine()
					if model.Reasoning {
						components.Micro(c, "推理", p.Muted())
					}
				})
				components.Mono(c, model.ID+" · "+contextLabel(model.ContextWindow)+
					" · 最多 "+strconv.Itoa(model.MaxTokens)+" tokens", 9.5, p.Muted()).SingleLine()
			})
			edit := myui.ButtonBase(c).Padding(4, 8).Radius(6).Label("编辑")
			if edit.Hovered() {
				edit.Background(p.RowHover())
			}
			edit.Children(func() {
				myui.Text(c, "编辑").FontSize(11.5).TextColor(p.Text())
			})
			edit.OnClick(func() {
				v.OnEditCustom(provider.ID, model.ID)
			})
			test := myui.ButtonBase(c).Padding(4, 8).Radius(6).Label("测试")
			if testing {
				test.Label("测试中…")
				test.Disabled(true)
			} else if test.Hovered() {
				test.Background(p.RowHover())
			}
			test.Children(func() {
				label := "测试"
				if testing {
					label = "测试中…"
				}
				myui.Text(c, label).FontSize(11.5).TextColor(p.Text())
			})
			test.OnClick(func() {
				v.OnTestCustom(provider.ID, model.ID)
			})
		})
		if hasResult {
			testResultLine(c, p, result)
		}
	})
}

// customForm 是添加或编辑自定义模型的内联表单。
func customForm(c *myui.Context, v View) {
	p := v.Palette
	form := v.CustomForm
	title := "添加自定义模型"
	if form.Editing {
		title = "编辑自定义模型"
	}
	card := myui.Column(c).FillWidth().Padding(16, 18).Gap(10).
		Background(p.Surface()).Radius(10).Border(1, p.Border())
	card.Children(func() {
		myui.Column(c).Gap(4).Children(func() {
			myui.Text(c, title).FontSize(13).FontWeight(600).TextColor(p.Text())
			myui.Text(c, "保存后写入模型供应商设置；API key 只保存在本机。").
				FontSize(11.5).TextColor(p.Muted())
		})
		myui.Row(c).FillWidth().Gap(10).Children(func() {
			formField(c, p, "供应商 ID", &form.ProviderID, "如 my-provider").Grow(1)
			formField(c, p, "显示名称", &form.ProviderName, "我的供应商").Grow(1)
		})
		myui.Row(c).FillWidth().Gap(10).Children(func() {
			formField(c, p, "Base URL", &form.BaseURL, "https://example.com/v1").Grow(2)
			formAPIField(c, v).Width(200)
		})
		myui.Row(c).FillWidth().Gap(10).Children(func() {
			formField(c, p, "模型 ID", &form.ModelID, "如 my-model").Grow(1)
			formField(c, p, "模型名称", &form.ModelName, "我的模型").Grow(1)
		})
		myui.Row(c).FillWidth().Gap(10).Children(func() {
			formField(c, p, "上下文窗口", &form.ContextWindow, "128000").Grow(1)
			formField(c, p, "最大输出 tokens", &form.MaxTokens, "8192").Grow(1)
		})
		formSecretField(c, p, "API Key", &form.APIKey, "sk-…")
		hint := "留空表示不保存 API key；凭据只保存在本机。"
		if form.HasAPIKey && form.APIKey == "" {
			hint = "已保存，留空不修改；凭据只保存在本机。"
		}
		myui.Text(c, hint).FontSize(11).TextColor(p.Muted())
		myui.Row(c).Gap(8).AlignItems(myui.Center).Children(func() {
			myui.Text(c, "启用推理").FontSize(12).TextColor(p.Text())
			myui.Switch(c, &form.Reasoning).Label("推理")
		})
		myui.Row(c).FillWidth().Gap(8).AlignItems(myui.Center).Children(func() {
			busy := v.FormBusy || v.FormTesting
			save := formAction(c, p, "保存", true)
			save.Disabled(busy)
			save.OnClick(func() { v.OnSaveCustom(false) })
			saveTest := formAction(c, p, "保存并测试", false)
			saveTest.Disabled(busy)
			saveTest.OnClick(func() { v.OnSaveCustom(true) })
			cancel := formAction(c, p, "取消", false)
			cancel.Disabled(busy)
			cancel.OnClick(v.OnCancelCustom)
			myui.Spacer(c)
			if v.FormBusy {
				myui.Text(c, "保存中…").FontSize(11.5).TextColor(p.Muted())
			} else if v.FormTesting {
				myui.Text(c, "测试中…").FontSize(11.5).TextColor(p.Muted())
			}
		})
		if v.FormError != "" {
			myui.Text(c, v.FormError).FontSize(11.5).TextColor(p.Danger())
		}
		if v.FormResult != nil {
			testResultLine(c, p, *v.FormResult)
		}
	})
}

// formField 是带标签的单行输入框。
func formField(c *myui.Context, p components.Palette, label string, value *string, placeholder string) myui.Element {
	return formInput(c, p, label, value, placeholder, false)
}

// formSecretField 是隐藏输入内容的单行输入框，用于 API key。
func formSecretField(c *myui.Context, p components.Palette, label string, value *string, placeholder string) myui.Element {
	return formInput(c, p, label, value, placeholder, true)
}

// formInput 渲染带标签的输入框；secret 为真时隐藏输入内容。
func formInput(c *myui.Context, p components.Palette, label string, value *string, placeholder string, secret bool) myui.Element {
	return myui.Column(c).Gap(4).Children(func() {
		myui.Text(c, label).FontSize(11.5).TextColor(p.Muted())
		myui.Row(c).FillWidth().Padding(5, 8).Radius(7).
			Background(p.Background()).Border(1, p.Border()).Children(func() {
			input := myui.TextInputBase(c, value).FillWidth().FontSize(12).
				Placeholder(placeholder).PlaceholderColor(p.Muted()).
				CaretColor(p.AccentInk()).SelectionColor(p.Selection())
			if secret {
				input.Password()
			}
		})
	})
}

// formAPIField 是 API 协议菜单。
func formAPIField(c *myui.Context, v View) myui.Element {
	p := v.Palette
	form := v.CustomForm
	return myui.Column(c).Gap(4).Children(func() {
		myui.Text(c, "API 协议").FontSize(11.5).TextColor(p.Muted())
		btn := myui.ButtonBase(c).FillWidth().Padding(5, 8).Radius(7).Label(form.API).
			Background(p.Background()).Border(1, p.Border())
		if btn.Hovered() {
			btn.Background(p.RowHover())
		}
		btn.Children(func() {
			myui.Row(c).FillWidth().Gap(6).AlignItems(myui.Center).Children(func() {
				myui.Text(c, form.API).FontSize(12).TextColor(p.Text()).Grow(1).SingleLine()
				myui.Icon(c, components.IconChevronDown).FontSize(9).TextColor(p.Muted())
			})
		})
		btn.Menu(func(menu *myui.Menu) {
			for _, option := range CustomAPIs {
				item := menu.Item(option)
				item.Radio(option == form.API)
				if item.Chosen() {
					form.API = option
				}
			}
		})
	})
}

// formAction 创建表单动作按钮；primary 使用强调背景。
func formAction(c *myui.Context, p components.Palette, label string, primary bool) myui.Element {
	btn := myui.ButtonBase(c).Padding(6, 12).Radius(7).Label(label)
	if primary {
		btn.Background(p.Accent())
	} else {
		btn.Background(p.Background()).Border(1, p.Border())
	}
	if btn.Hovered() && !primary {
		btn.Background(p.RowHover())
	}
	btn.Children(func() {
		myui.Text(c, label).FontSize(12).TextColor(p.Text())
	})
	return btn
}

// testResultLine 显示一次模型测试的成功或失败结果。
func testResultLine(c *myui.Context, p components.Palette, result session.ModelTestResult) {
	text := result.Error
	color := p.Danger()
	if result.OK {
		text = result.Message
		if text == "" {
			text = "连接成功"
		}
		color = p.Success()
	}
	if text == "" {
		text = "连接失败"
	}
	if result.LatencyMS > 0 {
		text += " · " + strconv.FormatInt(result.LatencyMS, 10) + "ms"
	}
	myui.Text(c, text).FontSize(11.5).TextColor(color)
	if result.Text != "" {
		myui.Text(c, result.Text).FontSize(10.5).TextColor(p.Muted()).SingleLine()
	}
}

// aboutSection 是版本、运行环境与项目链接。
func aboutSection(c *myui.Context, v View) {
	p := v.Palette
	myui.Column(c).FillWidth().AlignItems(myui.Center).Padding(20, 0, 10, 0).Gap(8).Children(func() {
		components.BrandLockup(c, p, 48, "本地 AI 编程代理")
		chip := myui.Row(c).Padding(4, 10).Radius(999).
			Background(p.Surface()).Border(1, p.Border())
		chip.Children(func() {
			components.Micro(c, "版本", p.Muted())
			components.Mono(c, displayVersion(v.Version), 10, p.Text())
		})
	})
	infoCard(c, v)
	linksCard(c, v)
	myui.Text(c, "seed 在本机运行，会话与设置只保存在本地。").FontSize(11.5).
		TextColor(p.Muted()).AlignSelf(myui.Center)
}

// infoCard 是版本、平台与设置文件路径。
func infoCard(c *myui.Context, v View) {
	p := v.Palette
	card := myui.Column(c).FillWidth().Padding(14, 16).Gap(10).
		Background(p.Surface()).Radius(10).Border(1, p.Border())
	card.Children(func() {
		myui.Text(c, "运行信息").FontSize(13).FontWeight(600).TextColor(p.Text())
		aboutRow(c, p, "版本", displayVersion(v.Version))
		aboutRow(c, p, "平台", v.Platform)
		configPathRow(c, v)
	})
}

// aboutRow 渲染一条标签与值。
func aboutRow(c *myui.Context, p components.Palette, label, value string) {
	myui.Row(c).FillWidth().Gap(12).AlignItems(myui.Center).Children(func() {
		myui.Text(c, label).FontSize(12).TextColor(p.Muted()).Width(72)
		components.Mono(c, value, 11, p.Text()).SingleLine().Grow(1)
	})
}

// configPathRow 显示设置文件路径，并允许复制。
func configPathRow(c *myui.Context, v View) {
	p := v.Palette
	path := v.ConfigPath
	if path == "" {
		path = "未找到配置文件"
	}
	myui.Row(c).FillWidth().Gap(12).AlignItems(myui.Center).Children(func() {
		myui.Text(c, "设置文件").FontSize(12).TextColor(p.Muted()).Width(72)
		components.Mono(c, path, 10.5, p.Text()).SingleLine().Grow(1)
		copyButton := components.IconButton(c, p, components.IconCopy, "复制设置路径", 20)
		if copyButton.Clicked() && v.ConfigPath != "" {
			mygo.Clipboard.WriteText(v.ConfigPath)
			c.Toast("已复制设置路径")
		}
	})
}

// linksCard 是项目链接。
func linksCard(c *myui.Context, v View) {
	p := v.Palette
	card := myui.Column(c).FillWidth().Padding(14, 16).Gap(8).
		Background(p.Surface()).Radius(10).Border(1, p.Border())
	card.Children(func() {
		myui.Text(c, "项目").FontSize(13).FontWeight(600).TextColor(p.Text())
		myui.Link(c, "GitHub 仓库", "https://github.com/lalavender/seed").TextColor(p.Link())
		myui.Link(c, "发布记录", "https://github.com/lalavender/seed/releases").TextColor(p.Link())
	})
}

// displayFont 把系统默认字体显示为中文名称。
func displayFont(name string) string {
	if name == "" || name == "system-ui" {
		return "系统默认"
	}
	return name
}

// displayVersion 返回界面展示的版本；空版本表示开发构建。
func displayVersion(version string) string {
	if version == "" {
		return "开发构建"
	}
	return "v" + version
}

// micro 是小号大写标签，用于设置页的分区标题。
func micro(c *myui.Context, text string, color myui.Color) myui.Element {
	return myui.Text(c, strings.ToUpper(text)).FontSize(9).
		FontWeight(600).LetterSpacing(0.9).TextColor(color)
}
