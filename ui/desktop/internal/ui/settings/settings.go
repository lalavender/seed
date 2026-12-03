// Package settings 渲染设置页并保存其开关与分类状态。
package settings

import (
	"strings"

	myui "github.com/egoist/mygo/ui"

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
}

var (
	iconBack     = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M19 12H5M11 18l-6-6 6-6"/></svg>`))
	iconSettings = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1-1.6 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.6-1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.6 1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>`))
	iconModel    = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M12 3l7 4v10l-7 4-7-4V7z"/><circle cx="12" cy="12" r="2" fill="currentColor" stroke="none"/></svg>`))
	iconFont     = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20l7-16h2l7 16"/><path d="M7.5 14h9"/></svg>`))
)

// Page 渲染整页设置：左侧分类导航，右侧分类内容。
func Page(c *myui.Context, v View) {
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

// body 渲染右侧内容；模型等其他分类的设置项后续补充。
func body(c *myui.Context, v View) {
	p := v.Palette
	category := Categories[v.State.Category]
	myui.Scroll(c).Grow(1).Children(func() {
		myui.Column(c).FillWidth().Padding(28, 32).Gap(16).Children(func() {
			myui.Text(c, category.Name).FontSize(20).FontWeight(700).TextColor(p.Text())
			if v.State.Category == 0 {
				generalSection(c, v)
				return
			}
			placeholderSection(c, v)
		})
	})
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
			myui.Text(c, v.State.Font).Font(v.State.Font).FontSize(12.5).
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

// placeholderSection 是尚未实现的分类占位。
func placeholderSection(c *myui.Context, v View) {
	p := v.Palette
	card := myui.Column(c).FillWidth().Padding(16, 18).Gap(6).
		Background(p.Surface()).Radius(10).Border(1, p.Border())
	card.Children(func() {
		myui.Text(c, "即将支持").FontSize(13).FontWeight(600).TextColor(p.Text())
		myui.Text(c, "该分类的设置项将在后续版本补充。").FontSize(12.5).
			TextColor(p.Muted())
	})
}

// micro 是小号大写标签，用于设置页的分区标题。
func micro(c *myui.Context, text string, color myui.Color) myui.Element {
	return myui.Text(c, strings.ToUpper(text)).FontSize(9).
		FontWeight(600).LetterSpacing(0.9).TextColor(color)
}
