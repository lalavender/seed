package ui

import (
	"context"

	"github.com/egoist/mygo"

	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/plugins"
)

// openPlugins 打开插件页并加载当前工作区的技能与扩展。
func (a *app) openPlugins() {
	a.settings.Close()
	if c := a.current(); c != nil {
		c.panel.Close()
	}
	a.plugins.OpenPage()
	a.loadPlugins()
}

// closePlugins 关闭插件页，返回会话界面。
func (a *app) closePlugins() {
	a.plugins.Close()
	a.refresh()
}

// selectPluginTab 切换插件页标签。
func (a *app) selectPluginTab(tab int) {
	a.plugins.SelectTab(tab)
	a.refresh()
}

// loadPlugins 异步拉取插件清单；用工作区预览客户端，不依赖聊天会话。
func (a *app) loadPlugins() {
	a.plugins.StartLoad()
	a.refresh()
	a.previewError = nil
	a.invalidateCommands()
	a.withPluginClient(func(client session.Client) {
		a.loadPluginsFrom(client)
	})
}

// loadPluginsFrom 用指定客户端读取清单并更新插件页。
func (a *app) loadPluginsFrom(client session.Client) {
	if a.win == nil {
		list, err := client.Plugins(context.Background())
		if err != nil {
			a.dropPreview(client)
			a.plugins.Fail(err)
		} else {
			a.setPluginList(list)
		}
		a.refresh()
		return
	}
	go func() {
		list, err := client.Plugins(context.Background())
		a.update(func() {
			if err != nil {
				a.dropPreview(client)
				a.plugins.Fail(err)
			} else {
				a.setPluginList(list)
			}
			a.refresh()
		})
	}()
}

// withPluginClient 等待工作区预览客户端就绪后执行插件操作。
func (a *app) withPluginClient(action func(session.Client)) {
	a.ensurePreview(a.currentWorkspace(), func(client session.Client, err error) {
		if err != nil {
			a.plugins.Fail(err)
			a.refresh()
			return
		}
		action(client)
	})
}

// invalidateCommands 让会话在下次输入斜杠时重新读取技能命令。
func (a *app) invalidateCommands() {
	if a.pending != nil {
		a.pending.commandsLoaded = false
	}
	for _, c := range a.chats {
		c.commandsLoaded = false
	}
}

// setPluginList 把会话层清单投影为插件页状态。
func (a *app) setPluginList(list session.PluginList) {
	skills := make([]plugins.Skill, 0, len(list.Skills))
	for _, item := range list.Skills {
		skills = append(skills, plugins.Skill{
			Name:        item.Name,
			Description: item.Description,
			Path:        item.Path,
			Scope:       item.Scope,
			Source:      item.Source,
			Enabled:     item.Enabled,
			Removable:   item.Removable,
		})
	}
	extensions := make([]plugins.Extension, 0, len(list.Extensions))
	for _, item := range list.Extensions {
		extensions = append(extensions, plugins.Extension{
			Name:      item.Name,
			Path:      item.Path,
			Scope:     item.Scope,
			Source:    item.Source,
			Enabled:   item.Enabled,
			Removable: item.Removable,
		})
	}
	a.plugins.SetList(skills, extensions)
}

// setPluginEnabled 启用或禁用资源，失败时保留旧清单并显示错误。
func (a *app) setPluginEnabled(kind session.PluginKind, path string, enabled bool) {
	a.plugins.StartLoad()
	a.refresh()
	a.withPluginClient(func(client session.Client) {
		go func() {
			list, err := client.SetPluginEnabled(context.Background(), kind, path, enabled)
			a.update(func() {
				if err != nil {
					a.plugins.Fail(err)
				} else {
					a.invalidateCommands()
					a.setPluginList(list)
				}
				a.refresh()
			})
		}()
	})
}

// deletePlugin 确认后删除技能或扩展。
func (a *app) deletePlugin(kind session.PluginKind, path, name string) {
	noun := "技能"
	if kind == session.PluginKindExtension {
		noun = "扩展"
	}
	result, err := mygo.Dialog.Message(mygo.MessageOptions{
		Parent:             a.win,
		Title:              "删除" + noun,
		Message:            "确定删除" + noun + "「" + name + "」？自动发现目录中的文件会被删除，此操作无法撤销。",
		Buttons:            []string{"取消", "删除"},
		DefaultButton:      0,
		CancelButton:       0,
		DestructiveButtons: []int{1},
	})
	if err != nil || result.Button != 1 {
		return
	}
	a.plugins.StartLoad()
	a.refresh()
	a.withPluginClient(func(client session.Client) {
		go func() {
			list, err := client.DeletePlugin(context.Background(), kind, path)
			a.update(func() {
				if err != nil {
					a.plugins.Fail(err)
				} else {
					a.invalidateCommands()
					a.setPluginList(list)
				}
				a.refresh()
			})
		}()
	})
}

// addSkill 选择全局/项目范围与技能文件夹，再复制到对应技能目录。
func (a *app) addSkill() {
	choice, err := mygo.Dialog.Message(mygo.MessageOptions{
		Parent:        a.win,
		Title:         "添加技能",
		Message:       "选择技能添加到哪里。",
		Buttons:       []string{"取消", "全局技能", "项目技能"},
		DefaultButton: 1,
		CancelButton:  0,
	})
	if err != nil || choice.Button == 0 {
		return
	}
	scope := session.PluginScopeGlobal
	if choice.Button == 2 {
		scope = session.PluginScopeProject
	}
	paths, err := mygo.Dialog.Open(mygo.OpenDialogOptions{
		Parent:      a.win,
		Title:       "选择技能文件夹",
		Directory:   true,
		ButtonLabel: "添加",
		Message:     "选择包含 SKILL.md 的文件夹",
	})
	if err != nil || len(paths) == 0 {
		return
	}
	a.plugins.StartLoad()
	a.refresh()
	a.withPluginClient(func(client session.Client) {
		go func() {
			list, err := client.AddSkill(context.Background(), scope, paths[0])
			a.update(func() {
				if err != nil {
					a.plugins.Fail(err)
				} else {
					a.invalidateCommands()
					a.plugins.SelectTab(int(plugins.TabSkills))
					a.setPluginList(list)
				}
				a.refresh()
			})
		}()
	})
}
