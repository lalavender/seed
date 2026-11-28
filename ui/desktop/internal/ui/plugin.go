package ui

import (
	"context"
	"errors"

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

// loadPlugins 异步拉取插件清单；会话尚未连接时提示稍后刷新。
func (a *app) loadPlugins() {
	a.plugins.StartLoad()
	a.refresh()
	client, ok := a.pluginClient()
	if !ok {
		return
	}
	go func() {
		list, err := client.Plugins(context.Background())
		a.update(func() {
			if err != nil {
				a.plugins.Fail(err)
			} else {
				a.setPluginList(list)
			}
			a.refresh()
		})
	}()
}

// pluginClient 返回当前会话的客户端；未连接时把错误写进插件页。
func (a *app) pluginClient() (session.Client, bool) {
	c := a.current()
	if c == nil || c.client == nil {
		a.plugins.Fail(errors.New("会话尚未连接，请稍后刷新"))
		a.refresh()
		return nil, false
	}
	return c.client, true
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
	client, ok := a.pluginClient()
	if !ok {
		return
	}
	a.plugins.StartLoad()
	a.refresh()
	go func() {
		list, err := client.SetPluginEnabled(context.Background(), kind, path, enabled)
		a.update(func() {
			if err != nil {
				a.plugins.Fail(err)
			} else {
				a.setPluginList(list)
			}
			a.refresh()
		})
	}()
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
	client, ok := a.pluginClient()
	if !ok {
		return
	}
	a.plugins.StartLoad()
	a.refresh()
	go func() {
		list, err := client.DeletePlugin(context.Background(), kind, path)
		a.update(func() {
			if err != nil {
				a.plugins.Fail(err)
			} else {
				a.setPluginList(list)
			}
			a.refresh()
		})
	}()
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
	client, ok := a.pluginClient()
	if !ok {
		return
	}
	a.plugins.StartLoad()
	a.refresh()
	go func() {
		list, err := client.AddSkill(context.Background(), scope, paths[0])
		a.update(func() {
			if err != nil {
				a.plugins.Fail(err)
			} else {
				a.plugins.SelectTab(int(plugins.TabSkills))
				a.setPluginList(list)
			}
			a.refresh()
		})
	}()
}
