// Package panel 是右侧面板：状态与操作（State、文件树/搜索/预览/终端、宽度）
// 以及渲染（View、Splitter）。
package panel

import (
	"fmt"

	"seed-desktop/internal/ui/components"

	"github.com/egoist/mygo/plugins/terminal"
	myui "github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/editor"
)

// panelFallbackWidth 是视图未提供宽度时的面板宽度。
const panelFallbackWidth float32 = 280

// View 渲染右侧面板：功能入口卡片、工作区文件树或文件预览。
// 与左侧栏一致，面板是独立圆角卡片，与主卡之间由拖动条留出间隙。
func View(c *myui.Context, m components.Model) {
	view := m.Current.Panel
	if view == nil {
		return
	}
	p := m.Palette
	width := view.Width
	if width <= 0 {
		width = panelFallbackWidth
	}
	column := myui.Column(c).Width(width).FillHeight().Clip().
		Background(p.Sidebar()).Radius(12).Border(1, p.Border())
	column.Children(func() {
		switch {
		case view.Home:
			panelHome(c, m)
		case view.File:
			panelFileView(c, m)
		case view.Terminal != nil:
			panelTerminalView(c, m)
		default:
			panelFiles(c, m)
		}
	})
}

// Splitter 是主卡与右侧面板之间的拖动条：拖动调整宽度，松手保存。
func Splitter(c *myui.Context, m components.Model) {
	if m.Current.Panel == nil {
		return
	}
	handle := myui.Box(c).Width(5).FillHeight().
		Cursor(myui.CursorResizeEW).Center()
	dx, _, pressed := handle.Dragged()
	if pressed && dx != 0 {
		m.Actions.ResizePanel(-dx)
	}
	if _, _, ended := handle.DragEnded(); ended {
		m.Actions.EndPanelResize()
	}
	if pressed || handle.Hovered() {
		handle.Children(func() {
			myui.Box(c).Width(2).Height(36).Radius(999).
				Background(m.Palette.Border())
		})
	}
}

// panelHome 展示两个功能入口卡片。
func panelHome(c *myui.Context, m components.Model) {
	myui.Column(c).FillWidth().Padding(12).Gap(10).Children(func() {
		panelCard(c, m, components.IconFolder, "工作区文件", "浏览会话工作区的文件", "⌘P", m.Actions.ShowPanelFiles)
		panelCard(c, m, components.IconTerminal, "新建终端", "在会话工作区运行命令", "⌃`", m.Actions.OpenTerminal)
	})
}

// panelCard 是一个功能入口卡片：图标、标题、说明与快捷键。
func panelCard(c *myui.Context, m components.Model, icon *myui.SVG, title, subtitle, shortcut string, action func()) {
	p := m.Palette
	card := myui.ButtonBase(c).FillWidth().Padding(10, 12).Radius(10).
		Label(title+" "+subtitle).Background(p.Surface()).Border(1, p.Border())
	if card.Hovered() {
		card.Background(p.SurfaceHover())
	}
	card.Children(func() {
		myui.Row(c).FillWidth().Gap(10).AlignItems(myui.Center).Children(func() {
			tile := myui.Box(c).Size(32, 32).Radius(8).
				Background(p.Accent().Alpha(0.10)).Center()
			tile.Children(func() {
				myui.Icon(c, icon).FontSize(15).TextColor(p.AccentInk())
			})
			myui.Column(c).Grow(1).Gap(2).Children(func() {
				myui.Text(c, title).FontSize(12.5).TextColor(p.Text())
				myui.Text(c, subtitle).FontSize(10.5).TextColor(p.Muted()).SingleLine()
			})
			if shortcut != "" {
				components.Mono(c, shortcut, 9, p.Muted())
			}
		})
	})
	card.OnClick(action)
}

// panelFileView 是文件的只读预览：表头带返回与文件名，正文为高亮代码视图。
func panelFileView(c *myui.Context, m components.Model) {
	view := m.Current.Panel
	p := m.Palette
	head := myui.Row(c).FillWidth().Padding(8, 10).Gap(6).AlignItems(myui.Center).
		BorderWidth(0, 0, 1, 0).BorderColor(p.Border())
	head.Children(func() {
		back := components.IconButton(c, p, components.IconBack, "返回文件列表", 22)
		if back.Clicked() {
			m.Actions.ShowPanelFiles()
		}
		components.Mono(c, view.FileName, 10, p.Text()).SingleLine().Tooltip(view.FilePath)
	})
	body := myui.Column(c).Grow(1).FillWidth()
	body.Children(func() {
		if view.Err != "" {
			myui.Row(c).FillWidth().Padding(10).Children(func() {
				myui.Text(c, view.Err).FontSize(10.5).TextColor(p.Danger())
			})
			return
		}
		if view.Editor != nil {
			view.Editor.Theme = editor.DefaultTheme(c.Theme())
			editor.View(c, view.Editor).Grow(1).FillWidth()
		}
	})
}

// panelTerminalView 是工作区内嵌终端：表头带返回，正文为终端视图。
func panelTerminalView(c *myui.Context, m components.Model) {
	view := m.Current.Panel
	p := m.Palette
	head := myui.Row(c).FillWidth().Padding(8, 10).Gap(6).AlignItems(myui.Center).
		BorderWidth(0, 0, 1, 0).BorderColor(p.Border())
	head.Children(func() {
		back := components.IconButton(c, p, components.IconBack, "返回", 22)
		if back.Clicked() {
			m.Actions.ShowPanelHome()
		}
		components.Micro(c, "终端", p.Muted())
		myui.Spacer(c)
		components.Mono(c, components.WorkspaceLabel(m.Current.Workspace), 9, p.Muted()).SingleLine()
	})
	myui.Column(c).Grow(1).FillWidth().Children(func() {
		if view.Terminal == nil {
			myui.Row(c).FillWidth().Padding(10).Center().Children(func() {
				myui.Text(c, "终端未启动").FontSize(11).TextColor(p.Muted())
			})
			return
		}
		terminal.View(c, view.Terminal).Grow(1).FillWidth()
	})
}

// panelFiles 渲染工作区文件：搜索框 + 文件树或搜索结果，行按层级缩进。
func panelFiles(c *myui.Context, m components.Model) {
	view := m.Current.Panel
	p := m.Palette
	head := myui.Row(c).FillWidth().Padding(8, 10).Gap(6).AlignItems(myui.Center).
		BorderWidth(0, 0, 1, 0).BorderColor(p.Border())
	head.Children(func() {
		back := components.IconButton(c, p, components.IconBack, "返回", 22)
		if back.Clicked() {
			m.Actions.ShowPanelHome()
		}
		components.Micro(c, "工作区文件", p.Muted())
		myui.Spacer(c)
		refresh := components.IconButton(c, p, components.IconRefresh, "刷新", 22)
		if refresh.Clicked() {
			m.Actions.RefreshPanel()
		}
	})
	panelSearchField(c, m)
	body := myui.Column(c).Grow(1).FillWidth()
	body.Children(func() {
		label := myui.Row(c).FillWidth().Padding(2, 10, 2, 10)
		label.Children(func() {
			components.Mono(c, components.WorkspaceLabel(m.Current.Workspace), 10, p.Muted())
		})
		switch {
		case view.Err != "":
			myui.Row(c).FillWidth().Padding(4, 10).Children(func() {
				myui.Text(c, view.Err).FontSize(10.5).TextColor(p.Danger())
			})
		case len(view.Rows) == 0:
			empty := "目录为空"
			if view.SearchActive {
				empty = "没有匹配文件"
			}
			myui.Row(c).FillWidth().Padding(10).Center().Children(func() {
				myui.Text(c, empty).FontSize(11).TextColor(p.Muted())
			})
		}
		if view.SearchActive && view.SearchFull && len(view.Rows) > 0 {
			myui.Row(c).FillWidth().Padding(0, 10, 2, 10).Children(func() {
				components.Micro(c, fmt.Sprintf("结果过多，仅显示前 %d 条", view.SearchLimit), p.Muted())
			})
		}
		if len(view.Rows) > 0 && view.List != nil {
			view.List.Key = func(i int) any { return view.Rows[i].Path }
			myui.List(c, view.List, len(view.Rows), func(i int) {
				selected := view.SearchActive && view.Selected != nil && i == *view.Selected
				panelFileRow(c, m, view.Rows[i], selected)
			}).Grow(1).Padding(4, 6).Gap(1)
		}
	})
}

// panelSearchField 是文件树上方的搜索框：输入即过滤，Esc 或按钮清除。
func panelSearchField(c *myui.Context, m components.Model) {
	view := m.Current.Panel
	if view.Search == nil {
		return
	}
	p := m.Palette
	myui.Row(c).FillWidth().Padding(6, 10, 2, 10).Children(func() {
		field := myui.Row(c).FillWidth().Gap(6).AlignItems(myui.Center).
			Padding(4, 6).Radius(7).Background(p.Background()).Border(1, p.Border())
		field.Children(func() {
			myui.Icon(c, components.IconSearch).FontSize(11).TextColor(p.Muted())
			in := myui.TextInputBase(c, view.Search).Grow(1).FontSize(11.5).
				Placeholder("搜索工作区文件").PlaceholderColor(p.Muted()).
				CaretColor(p.AccentInk()).SelectionColor(p.Selection()).AutoFocus()
			in.OnTextKey(func(k myui.TextKey) bool {
				switch k.Key {
				case myui.KeyEscape:
					*view.Search = ""
					return true
				case myui.KeyDown, myui.KeyUp:
					if view.Selected == nil || len(view.Rows) == 0 {
						return false
					}
					next := *view.Selected
					if k.Key == myui.KeyDown {
						next = min(next+1, len(view.Rows)-1)
					} else {
						next = max(next-1, 0)
					}
					*view.Selected = next
					if view.List != nil {
						view.List.ScrollIntoView(next)
					}
					return true
				case myui.KeyEnter:
					if view.Selected == nil || *view.Selected < 0 || *view.Selected >= len(view.Rows) {
						return false
					}
					m.Actions.OpenPanelFile(view.Rows[*view.Selected].Path)
					return true
				}
				return false
			})
			if *view.Search != "" {
				clear := components.IconButton(c, p, components.IconClose, "清除搜索", 16)
				if clear.Clicked() {
					*view.Search = ""
				}
			}
		})
	})
}

// panelFileRow 是文件树或搜索结果的一行：目录点击展开，文件点击在面板内预览；
// selected 为搜索结果里键盘选中的行。
func panelFileRow(c *myui.Context, m components.Model, row components.PanelRow, selected bool) {
	p := m.Palette
	line := myui.ButtonBase(c).FillWidth().Padding(3, 6).Radius(6).Label(row.Path)
	switch {
	case selected:
		line.Background(p.Selection())
	case line.Hovered():
		line.Background(p.RowHover())
	}
	line.Children(func() {
		myui.Row(c).FillWidth().Gap(6).AlignItems(myui.Center).Children(func() {
			if indent := float32(row.Depth) * 12; indent > 0 {
				myui.Box(c).Width(indent)
			}
			if row.Dir {
				arrow := components.IconChevronRight
				if row.Expanded {
					arrow = components.IconChevronDown
				}
				myui.Icon(c, arrow).FontSize(9).TextColor(p.Muted()).Width(10)
			} else {
				myui.Box(c).Width(10)
			}
			icon := components.IconFile
			if row.Dir {
				icon = components.IconFolder
			}
			myui.Icon(c, icon).FontSize(12).TextColor(p.Muted())
			myui.Text(c, row.Name).FontSize(11.5).TextColor(p.Text()).SingleLine().Grow(1)
			if row.Detail != "" {
				components.Mono(c, row.Detail, 9, p.Muted()).MaxWidth(140).SingleLine()
			}
		})
	})
	line.OnClick(func() {
		if row.Dir {
			m.Actions.TogglePanelDir(row.Path)
			return
		}
		m.Actions.OpenPanelFile(row.Path)
	})
}
