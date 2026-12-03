// Package plugins 渲染插件页：技能与扩展两个标签页，并保存页面状态。
package plugins

import (
	"os"
	"strconv"
	"strings"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/ui/components"
)

// Tab 是插件页的标签页。
type Tab int

const (
	TabSkills Tab = iota
	TabExtensions
)

const (
	ScopeGlobal  = "global"
	ScopeProject = "project"

	SourceAuto    = "auto"
	SourceCustom  = "custom"
	SourcePackage = "package"
)

// Skill 是技能清单的一行。
type Skill struct {
	Name        string
	Description string
	Path        string
	Scope       string
	Source      string
	Enabled     bool
	Removable   bool
}

// Extension 是扩展清单的一行。
type Extension struct {
	Name      string
	Path      string
	Scope     string
	Source    string
	Enabled   bool
	Removable bool
}

// State 是插件页的打开状态、当前标签与最近一次清单。
type State struct {
	Open       bool
	Tab        Tab
	Skills     []Skill
	Extensions []Extension
	Loading    bool
	Loaded     bool
	Error      string
}

// OpenPage 打开插件页。
func (s *State) OpenPage() { s.Open = true }

// Close 关闭插件页。
func (s *State) Close() { s.Open = false }

// SelectTab 切换标签，越界时忽略。
func (s *State) SelectTab(tab int) {
	if tab == int(TabSkills) || tab == int(TabExtensions) {
		s.Tab = Tab(tab)
	}
}

// StartLoad 开始加载并清空上一次的错误。
func (s *State) StartLoad() {
	s.Loading = true
	s.Error = ""
}

// SetList 用成功返回的清单替换当前内容。
func (s *State) SetList(skills []Skill, extensions []Extension) {
	s.Skills = skills
	s.Extensions = extensions
	s.Loading = false
	s.Loaded = true
	s.Error = ""
}

// Fail 记录加载或操作错误。
func (s *State) Fail(err error) {
	s.Loading = false
	s.Error = err.Error()
}

// View 是渲染插件页所需的数据与动作。
type View struct {
	Palette components.Palette
	Font    string
	// Embedded 表示页面嵌入会话主区域，不再套一层整窗边框。
	Embedded          bool
	State             State
	OnClose           func()
	OnSelect          func(tab int)
	OnRefresh         func()
	OnAddSkill        func()
	OnToggleSkill     func(path string, enabled bool)
	OnDeleteSkill     func(path, name string)
	OnToggleExtension func(path string, enabled bool)
	OnDeleteExtension func(path, name string)
}

var iconBack = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M19 12H5M11 18l-6-6 6-6"/></svg>`))
var iconTrash = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M10 11v6M14 11v6"/></svg>`))
var iconRefresh = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6v5h-5M4 18v-5h5"/><path d="M18.5 9a7 7 0 0 0-12-3L4 8M5.5 15a7 7 0 0 0 12 3l2.5-2"/></svg>`))
var iconSkill = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l2.4 5.4L20 10l-4.4 3.8L17 20l-5-3.2L7 20l1.4-6.2L4 10l5.6-1.6z"/></svg>`))
var iconExtension = myui.MustParseSVG([]byte(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 3a2 2 0 0 1 4 0v1h3a2 2 0 0 1 2 2v3h-1a2 2 0 0 0 0 4h1v3a2 2 0 0 1-2 2h-3v-1a2 2 0 0 0-4 0v1H7a2 2 0 0 1-2-2v-3h1a2 2 0 0 0 0-4H5V6a2 2 0 0 1 2-2h3z"/></svg>`))

// Page 渲染插件管理：头部返回与操作、标签栏、清单。
// Embedded 为真时直接渲染在会话主区域，不再套一层整窗边框。
func Page(c *myui.Context, v View) {
	if v.Embedded {
		pageContent(c, v)
		return
	}
	p := v.Palette
	myui.Column(c).Fill().Padding(5).Background(p.Frame()).Font(v.Font).Children(func() {
		panel := myui.Column(c).Grow(1).FillWidth().Background(p.Background()).
			Radius(12).Border(1, p.Border())
		panel.Children(func() {
			pageContent(c, v)
		})
	})
}

// pageContent 是页面的实际内容，供整窗与嵌入两种模式共用。
func pageContent(c *myui.Context, v View) {
	p := v.Palette
	myui.Column(c).Grow(1).FillWidth().Font(v.Font).Children(func() {
		header(c, v)
		tabs(c, v)
		myui.Scroll(c).Grow(1).Children(func() {
			myui.Column(c).MaxWidth(860).FillWidth().AlignSelf(myui.Center).
				Padding(18, 22, 28, 22).Gap(16).Children(func() {
				if v.State.Error != "" {
					errorCard(c, v)
				}
				if v.State.Loading && !v.State.Loaded {
					myui.Text(c, "加载中…").FontSize(13).TextColor(p.Muted())
					return
				}
				if v.State.Tab == TabSkills {
					skillsSection(c, v)
					return
				}
				extensionsSection(c, v)
			})
		})
	})
}

// header 是插件页顶部：返回、标题与当前标签页操作。
func header(c *myui.Context, v View) {
	p := v.Palette
	myui.Row(c).FillWidth().Padding(14, 18).Gap(10).
		AlignItems(myui.Center).BorderWidth(0, 0, 1, 0).
		BorderColor(p.Border()).Children(func() {
		back := myui.ButtonBase(c).Padding(6, 8).Radius(6).Label("返回")
		if back.Hovered() {
			back.Background(p.RowHover())
		}
		back.Children(func() {
			myui.Row(c).Gap(6).AlignItems(myui.Center).Children(func() {
				myui.Icon(c, iconBack).FontSize(13).TextColor(p.Muted())
				myui.Text(c, "返回").FontSize(13)
			})
		})
		back.OnClick(v.OnClose)
		components.BrandMark(c, p, 26)
		myui.Column(c).Gap(1).Children(func() {
			myui.Text(c, "插件").FontSize(18).FontWeight(700).TextColor(p.Text())
			myui.Text(c, "管理技能与扩展").FontSize(12).TextColor(p.Muted())
		})
		myui.Spacer(c)
		if v.State.Tab == TabSkills {
			add := myui.PrimaryButton(c, "添加技能").Disabled(v.State.Loading)
			if add.Clicked() {
				v.OnAddSkill()
			}
		}
		refresh := iconButton(c, p, iconRefresh, "刷新", 30)
		refresh.Disabled(v.State.Loading)
		if refresh.Clicked() {
			v.OnRefresh()
		}
	})
}

// tabs 是技能/扩展标签栏，选中项使用高亮背景。
func tabs(c *myui.Context, v View) {
	p := v.Palette
	myui.Row(c).FillWidth().Padding(8, 18).Gap(4).
		BorderWidth(0, 0, 1, 0).BorderColor(p.Border()).Children(func() {
		tabItem(c, v, TabSkills, "技能", len(v.State.Skills), iconSkill)
		tabItem(c, v, TabExtensions, "扩展", len(v.State.Extensions), iconExtension)
	})
}

func tabItem(c *myui.Context, v View, tab Tab, label string, count int, icon *myui.SVG) {
	p := v.Palette
	selected := v.State.Tab == tab
	btn := myui.ButtonBase(c).Padding(7, 10).Radius(7).Label(label)
	if selected {
		btn.Background(p.Selection())
	} else if btn.Hovered() {
		btn.Background(p.RowHover())
	}
	btn.Children(func() {
		myui.Row(c).Gap(7).AlignItems(myui.Center).Children(func() {
			color := p.Muted()
			if selected {
				color = p.AccentInk()
			}
			myui.Icon(c, icon).FontSize(14).TextColor(color)
			myui.Text(c, label).FontSize(13).FontWeight(600).TextColor(p.Text())
			myui.Text(c, strconv.Itoa(count)).FontSize(10).FontWeight(600).
				TextColor(p.Muted())
		})
	})
	btn.OnClick(func() {
		v.OnSelect(int(tab))
	})
}

func skillsSection(c *myui.Context, v View) {
	if len(v.State.Skills) == 0 {
		emptyCard(c, v, "还没有技能", "点击右上角「添加技能」，选择一个包含 SKILL.md 的文件夹。")
		return
	}
	global, project := splitSkills(v.State.Skills)
	skillGroup(c, v, "全局技能", global)
	skillGroup(c, v, "项目技能", project)
}

func skillGroup(c *myui.Context, v View, title string, items []Skill) {
	p := v.Palette
	if len(items) == 0 {
		return
	}
	myui.Column(c).FillWidth().Gap(8).Children(func() {
		myui.Row(c).Gap(8).AlignItems(myui.Center).Children(func() {
			myui.Text(c, title).FontSize(13).FontWeight(600).TextColor(p.Text())
			myui.Text(c, strconv.Itoa(len(items))).FontSize(10).TextColor(p.Muted())
		})
		card := myui.Column(c).FillWidth().Background(p.Surface()).Radius(10).
			Border(1, p.Border())
		card.Children(func() {
			for i, item := range items {
				skillRow(c, v, item)
				if i < len(items)-1 {
					myui.Box(c).Height(1).FillWidth().Background(p.Border())
				}
			}
		})
	})
}

func skillRow(c *myui.Context, v View, item Skill) {
	p := v.Palette
	myui.Row(c).FillWidth().Padding(12, 14).Gap(12).
		AlignItems(myui.Center).Children(func() {
		rowIcon(c, p, iconSkill, item.Enabled)
		myui.Column(c).Grow(1).Gap(2).Children(func() {
			myui.Row(c).Gap(8).AlignItems(myui.Center).Children(func() {
				myui.Text(c, item.Name).FontSize(13).FontWeight(600).
					TextColor(p.Text()).SingleLine()
				scopeBadge(c, p, item.Scope)
				if !item.Enabled {
					myui.Text(c, "已禁用").FontSize(10).FontWeight(600).
						TextColor(p.Muted())
				}
				if item.Source == SourcePackage {
					myui.Text(c, "来自包").FontSize(10).TextColor(p.Muted())
				}
			})
			myui.Text(c, item.Description).FontSize(12).TextColor(p.Muted()).
				SingleLine()
			myui.Text(c, displayPath(item.Path)).FontSize(10.5).
				TextColor(p.Muted()).SingleLine()
		})
		if item.Source != SourcePackage {
			enabled := item.Enabled
			sw := myui.Switch(c, &enabled).Label("启用")
			sw.Disabled(v.State.Loading)
			if sw.Changed() {
				v.OnToggleSkill(item.Path, enabled)
			}
		}
		if item.Removable {
			remove := iconButton(c, p, iconTrash, "删除", 28)
			remove.Disabled(v.State.Loading)
			if remove.Clicked() {
				v.OnDeleteSkill(item.Path, item.Name)
			}
		}
	})
}

func extensionsSection(c *myui.Context, v View) {
	if len(v.State.Extensions) == 0 {
		emptyCard(c, v, "还没有扩展", "把 .py 文件放入 ~/.seed/agent/extensions 或项目的 .seed/extensions 后刷新。")
		return
	}
	global, project := splitExtensions(v.State.Extensions)
	extensionGroup(c, v, "全局扩展", global)
	extensionGroup(c, v, "项目扩展", project)
}

func extensionGroup(c *myui.Context, v View, title string, items []Extension) {
	p := v.Palette
	if len(items) == 0 {
		return
	}
	myui.Column(c).FillWidth().Gap(8).Children(func() {
		myui.Row(c).Gap(8).AlignItems(myui.Center).Children(func() {
			myui.Text(c, title).FontSize(13).FontWeight(600).TextColor(p.Text())
			myui.Text(c, strconv.Itoa(len(items))).FontSize(10).TextColor(p.Muted())
		})
		card := myui.Column(c).FillWidth().Background(p.Surface()).Radius(10).
			Border(1, p.Border())
		card.Children(func() {
			for i, item := range items {
				extensionRow(c, v, item)
				if i < len(items)-1 {
					myui.Box(c).Height(1).FillWidth().Background(p.Border())
				}
			}
		})
	})
}

func extensionRow(c *myui.Context, v View, item Extension) {
	p := v.Palette
	myui.Row(c).FillWidth().Padding(12, 14).Gap(12).
		AlignItems(myui.Center).Children(func() {
		rowIcon(c, p, iconExtension, item.Enabled)
		myui.Column(c).Grow(1).Gap(2).Children(func() {
			myui.Row(c).Gap(8).AlignItems(myui.Center).Children(func() {
				myui.Text(c, item.Name).FontSize(13).FontWeight(600).
					TextColor(p.Text()).SingleLine()
				scopeBadge(c, p, item.Scope)
				if !item.Enabled {
					myui.Text(c, "已禁用").FontSize(10).FontWeight(600).
						TextColor(p.Muted())
				}
				if item.Source == SourcePackage {
					myui.Text(c, "来自包").FontSize(10).TextColor(p.Muted())
				}
			})
			myui.Text(c, displayPath(item.Path)).FontSize(10.5).
				TextColor(p.Muted()).SingleLine()
		})
		if item.Source != SourcePackage {
			enabled := item.Enabled
			sw := myui.Switch(c, &enabled).Label("启用")
			sw.Disabled(v.State.Loading)
			if sw.Changed() {
				v.OnToggleExtension(item.Path, enabled)
			}
		}
		if item.Removable {
			remove := iconButton(c, p, iconTrash, "删除", 28)
			remove.Disabled(v.State.Loading)
			if remove.Clicked() {
				v.OnDeleteExtension(item.Path, item.Name)
			}
		}
	})
}

func rowIcon(c *myui.Context, p components.Palette, icon *myui.SVG, enabled bool) {
	color := p.AccentInk()
	if !enabled {
		color = p.Muted()
	}
	tile := myui.Box(c).Size(32, 32).Radius(8).Background(p.Background()).Center()
	tile.Children(func() {
		myui.Icon(c, icon).FontSize(15).TextColor(color)
	})
}

func scopeBadge(c *myui.Context, p components.Palette, scope string) {
	label := "全局"
	if scope == ScopeProject {
		label = "项目"
	}
	myui.Text(c, label).FontSize(9).FontWeight(600).LetterSpacing(0.6).
		TextColor(p.Muted())
}

func emptyCard(c *myui.Context, v View, title, hint string) {
	p := v.Palette
	card := myui.Column(c).FillWidth().Padding(18, 20).Gap(4).
		Background(p.Surface()).Radius(10).Border(1, p.Border())
	card.Children(func() {
		myui.Text(c, title).FontSize(13).FontWeight(600).TextColor(p.Text())
		myui.Text(c, hint).FontSize(12).TextColor(p.Muted())
	})
}

func errorCard(c *myui.Context, v View) {
	p := v.Palette
	card := myui.Column(c).FillWidth().Padding(12, 14).Gap(6).
		Background(p.Surface()).Radius(10).Border(1, p.Border())
	card.Children(func() {
		myui.Text(c, "操作失败").FontSize(12).FontWeight(600).
			TextColor(p.Danger())
		myui.Text(c, v.State.Error).FontSize(12).TextColor(p.Muted())
	})
}

func iconButton(c *myui.Context, p components.Palette, icon *myui.SVG, label string, size float32) myui.Element {
	btn := myui.ButtonBase(c).Size(size, size).Radius(size * 0.24).Center().
		Label(label).Tooltip(label)
	if btn.Hovered() {
		btn.Background(p.RowHover())
	}
	btn.Children(func() {
		myui.Icon(c, icon).FontSize(size * 0.48).TextColor(p.Muted())
	})
	return btn
}

func splitSkills(items []Skill) ([]Skill, []Skill) {
	var global, project []Skill
	for _, item := range items {
		if item.Scope == ScopeProject {
			project = append(project, item)
		} else {
			global = append(global, item)
		}
	}
	return global, project
}

func splitExtensions(items []Extension) ([]Extension, []Extension) {
	var global, project []Extension
	for _, item := range items {
		if item.Scope == ScopeProject {
			project = append(project, item)
		} else {
			global = append(global, item)
		}
	}
	return global, project
}

func displayPath(path string) string {
	home, err := os.UserHomeDir()
	if err == nil && home != "" {
		if path == home {
			return "~"
		}
		if strings.HasPrefix(path, home+string(os.PathSeparator)) {
			return "~" + path[len(home):]
		}
	}
	return path
}
