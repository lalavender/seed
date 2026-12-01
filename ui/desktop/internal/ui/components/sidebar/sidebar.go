// Package sidebar 是左侧面板：状态与操作（工作区增删、项目树偏好、宽度）
// 以及渲染（Sidebar、Splitter、RenameDialog、主题切换）。
package sidebar

import (
	"fmt"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

// Sidebar 渲染侧栏：顶部 logo、功能区、工作区树与底部操作。
func Sidebar(c *myui.Context, m components.Model) {
	if m.SidebarCollapsed {
		collapsedSidebar(c, m)
		return
	}
	p := m.Palette
	myui.Column(c).Width(m.SidebarWidth).FillHeight().Background(p.Sidebar()).
		Radius(12).Border(1, p.Border()).Children(func() {
		brandRow(c, m)
		functionArea(c, m)
		workspaceArea(c, m)
		myui.Row(c).Padding(8, 12).BorderWidth(1, 0, 0, 0).BorderColor(p.Border()).
			AlignItems(myui.Center).Gap(6).Children(func() {
			themeButton(c, m)
			updateButton(c, m)
			settings := components.IconButton(c, p, components.IconSettings, "设置", 28)
			if settings.Clicked() {
				m.Actions.OpenSettings()
			}
			collapse := components.IconButton(c, p, components.IconSidebarCollapse, "收起侧边栏", 28)
			if collapse.Clicked() {
				m.Actions.ToggleSidebar()
			}
		})
	})
}

// brandRow 是顶部品牌区：logo 方块与名称。
func brandRow(c *myui.Context, m components.Model) {
	p := m.Palette
	myui.Row(c).Padding(12, 14).Gap(8).AlignItems(myui.Center).Children(func() {
		components.BrandTile(c, p, 24)
		myui.Text(c, "seed").FontSize(14).FontWeight(700)
	})
}

// functionArea 是功能区；当前只有插件入口，后续在此补充。
func functionArea(c *myui.Context, m components.Model) {
	p := m.Palette
	myui.Column(c).Padding(4, 8, 2, 8).Children(func() {
		myui.Row(c).Padding(6, 6, 2, 6).Children(func() {
			components.Micro(c, "功能区", p.Muted())
		})
		item := myui.ButtonBase(c).FillWidth().Padding(6, 8).Radius(6).
			Label("插件").Tooltip("插件")
		if item.Hovered() {
			item.Background(p.RowHover())
		}
		item.Children(func() {
			myui.Row(c).FillWidth().Gap(8).AlignItems(myui.Center).Children(func() {
				myui.Icon(c, components.IconPlugins).FontSize(14).TextColor(p.AccentInk())
				myui.Text(c, "插件").FontSize(13).Grow(1)
			})
		})
		item.OnClick(func() {
			m.Actions.OpenPlugins()
		})
	})
}

// workspaceArea 是工作区：标题、工作区操作与可折叠的项目会话树。
func workspaceArea(c *myui.Context, m components.Model) {
	p := m.Palette
	myui.Column(c).Grow(1).Children(func() {
		myui.Row(c).Padding(8, 14, 4, 10).AlignItems(myui.Center).Children(func() {
			components.Micro(c, "工作区", p.Muted())
			myui.Spacer(c)
			add := components.IconButton(c, p, components.IconPlus, "工作区操作", 20)
			add.Menu(func(menu *myui.Menu) {
				if menu.Item("新建工作区…").Chosen() {
					m.Actions.NewWorkspace()
				}
				if menu.Item("导入工作区…").Chosen() {
					m.Actions.ImportWorkspace()
				}
			})
		})
		myui.Scroll(c).Grow(1).Children(func() {
			myui.Column(c).Padding(6, 8).Children(func() {
				for pi, project := range m.Projects {
					projectRow(c, m, pi, project)
					if project.Collapsed {
						continue
					}
					for _, item := range project.Sessions {
						if item.Archived && !project.ShowArchived {
							continue
						}
						sessionRow(c, m, item)
					}
				}
			})
		})
	})
}

// projectRow 是项目分组行：折叠箭头、名称、右键菜单与新建会话按钮。
func projectRow(c *myui.Context, m components.Model, index int, project components.Project) {
	p := m.Palette
	weight := 500
	if index == m.ActiveProject {
		weight = 600
	}
	chevron := components.IconChevronDown
	if project.Collapsed {
		chevron = components.IconChevronRight
	}
	myui.Row(c).Padding(4, 4, 2, 4).Gap(2).AlignItems(myui.Center).Children(func() {
		toggle := myui.ButtonBase(c).Grow(1).Padding(6, 6).Radius(6).
			Label(project.Name).Tooltip(project.Workspace)
		if toggle.Hovered() {
			toggle.Background(p.RowHover())
		}
		toggle.Children(func() {
			myui.Row(c).FillWidth().Gap(6).AlignItems(myui.Center).Children(func() {
				myui.Icon(c, chevron).FontSize(10).TextColor(p.Muted())
				myui.Icon(c, components.IconFolder).FontSize(14).TextColor(p.AccentInk())
				myui.Text(c, project.Name).FontSize(13).FontWeight(weight).
					Grow(1).SingleLine()
			})
		})
		toggle.ContextMenu(func(menu *myui.Menu) {
			projectMenu(menu, m, index, project)
		})
		toggle.OnClick(func() {
			m.Actions.ToggleProject(index)
		})
		add := components.IconButton(c, p, components.IconPlus, "新建会话", 22)
		add.OnClick(func() {
			m.Actions.NewSessionInProject(index)
		})
	})
}

func projectMenu(menu *myui.Menu, m components.Model, index int, project components.Project) {
	if menu.Item("重命名…").Chosen() {
		m.Actions.BeginProjectRename(index)
	}
	pinLabel := "置顶"
	if project.Pinned {
		pinLabel = "取消置顶"
	}
	if menu.Item(pinLabel).Chosen() {
		m.Actions.ToggleProjectPin(index)
	}
	if menu.Item("新建会话").Chosen() {
		m.Actions.NewSessionInProject(index)
	}
	menu.Separator()
	collapseLabel := "折叠"
	if project.Collapsed {
		collapseLabel = "展开"
	}
	if menu.Item(collapseLabel).Chosen() {
		m.Actions.ToggleProject(index)
	}
	if project.ArchivedCount > 0 {
		archiveLabel := "显示已归档"
		if project.ShowArchived {
			archiveLabel = "隐藏已归档"
		}
		if menu.Item(archiveLabel).Chosen() {
			m.Actions.ToggleShowArchived(index)
		}
	}
	menu.Separator()
	remove := menu.Item("移除工作区")
	remove.Disabled(len(m.Projects) <= 1)
	if remove.Chosen() {
		m.Actions.RemoveWorkspace(index)
	}
}

// sessionRow 渲染缩进在项目下方的会话条目。
func sessionRow(c *myui.Context, m components.Model, item components.SessionItem) {
	p := m.Palette
	selected := item.ID == m.SelectedSessionID
	myui.Row(c).Height(32).Padding(0, 0, 0, 22).AlignItems(myui.Stretch).Children(func() {
		btn := myui.ButtonBase(c).Grow(1).Padding(6, 10).Radius(6).
			Label(item.Title)
		if selected {
			btn.Background(p.Selection())
		} else if btn.Hovered() {
			btn.Background(p.RowHover())
		}
		btn.Children(func() {
			myui.Row(c).FillWidth().AlignItems(myui.Center).Children(func() {
				weight := 500
				if selected {
					weight = 600
				}
				title := myui.Text(c, item.Title).FontSize(13).
					FontWeight(weight).Grow(1).SingleLine()
				if item.Archived {
					title.Opacity(0.55)
					components.Micro(c, "归档", p.Muted())
				} else if item.Busy {
					myui.Box(c).Size(5, 5).Radius(999).Background(p.Accent())
				}
			})
		})
		btn.ContextMenu(func(menu *myui.Menu) {
			sessionMenu(menu, m, item)
		})
		btn.OnClick(func() {
			m.Actions.SelectSession(item.ID)
		})
	})
}

func sessionMenu(menu *myui.Menu, m components.Model, item components.SessionItem) {
	if menu.Item("重命名…").Chosen() {
		m.Actions.BeginSessionRename(item.ID)
	}
	pinLabel := "置顶"
	if item.Pinned {
		pinLabel = "取消置顶"
	}
	if menu.Item(pinLabel).Chosen() {
		m.Actions.ToggleSessionPin(item.ID)
	}
	archiveLabel := "归档"
	if item.Archived {
		archiveLabel = "取消归档"
	}
	if menu.Item(archiveLabel).Chosen() {
		m.Actions.ToggleSessionArchive(item.ID)
	}
	if menu.Item("导出 Markdown…").Chosen() {
		m.Actions.ExportSession(item.ID)
	}
	menu.Separator()
	if menu.Item("删除").Danger().Chosen() {
		m.Actions.DeleteSession(item.ID)
	}
}

// updateButton 在设置旁展示可用更新；点击开始下载并安装。
func updateButton(c *myui.Context, m components.Model) {
	if m.UpdateVersion == "" {
		return
	}
	label := "更新到 " + m.UpdateVersion
	if m.Updating {
		label = fmt.Sprintf("更新中 %d%%", int(m.UpdateProgress*100))
	}
	update := myui.ButtonBase(c).Size(28, 28).Radius(7).Center().
		Label(label).Tooltip(label)
	if update.Hovered() {
		update.Background(m.Palette.SurfaceHover())
	}
	update.Children(func() {
		myui.Icon(c, components.IconUpdate).FontSize(13).
			TextColor(m.Palette.AccentInk())
	})
	if !m.Updating && update.Clicked() {
		m.Actions.InstallUpdate()
	}
}

// collapsedSidebar 是收起后的窄条：项目图标在顶部，主题与展开按钮在底部。
func collapsedSidebar(c *myui.Context, m components.Model) {
	p := m.Palette
	myui.Column(c).Width(52).FillHeight().Background(p.Sidebar()).
		Radius(12).Border(1, p.Border()).Children(func() {
		myui.Column(c).Padding(10, 8).Gap(4).AlignItems(myui.Center).Children(func() {
			components.BrandTile(c, p, 24)
			myui.Box(c).Width(24).Height(1).Background(p.Border()).MarginY(4)
			for i, project := range m.Projects {
				active := i == m.ActiveProject
				tile := myui.ButtonBase(c).Size(32, 32).Radius(7).Center().
					Label(project.Name).Tooltip(project.Name)
				if active {
					tile.Background(p.Selection())
				} else if tile.Hovered() {
					tile.Background(p.SurfaceHover())
				}
				tile.Children(func() {
					color := p.Muted()
					if active {
						color = p.AccentInk()
					}
					myui.Icon(c, components.IconFolder).FontSize(14).TextColor(color)
				})
				if tile.Clicked() {
					m.Actions.OpenProject(i)
				}
			}
		})
		myui.Spacer(c)
		myui.Column(c).Padding(8, 10).Gap(6).AlignItems(myui.Center).Children(func() {
			themeButton(c, m)
			plugins := components.IconButton(c, p, components.IconPlugins, "插件", 28)
			if plugins.Clicked() {
				m.Actions.OpenPlugins()
			}
			updateButton(c, m)
			settings := components.IconButton(c, p, components.IconSettings, "设置", 28)
			if settings.Clicked() {
				m.Actions.OpenSettings()
			}
			expand := components.IconButton(c, p, components.IconSidebarExpand, "展开侧边栏", 28)
			if expand.Clicked() {
				m.Actions.ToggleSidebar()
			}
		})
	})
}
