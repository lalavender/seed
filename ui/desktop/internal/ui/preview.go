package ui

import (
	"context"
	"errors"

	"seed-desktop/internal/session"
)

// previewWaiter 是工作区预览客户端就绪后的回调；回调在界面线程执行。
type previewWaiter func(session.Client, error)

// currentWorkspace 返回当前会话所属工作区；没有会话时退回侧栏的第一个工作区。
func (a *app) currentWorkspace() string {
	if c := a.current(); c != nil && c.workspace != "" {
		return c.workspace
	}
	if a.activeProject != "" {
		return a.activeProject
	}
	if len(a.side.Workspaces) > 0 {
		return a.side.Workspaces[0]
	}
	return "~"
}

// ensurePreview 取得工作区预览客户端。预览客户端用 --no-session 启动，
// 只读取模型、技能命令与插件清单，因此插件页和新建会话都不必先附着聊天会话。
func (a *app) ensurePreview(workspace string, done previewWaiter) {
	if workspace == "" {
		workspace = a.currentWorkspace()
	}
	if a.previewError != nil && a.previewWorkspace == workspace {
		if done != nil {
			done(nil, a.previewError)
		}
		return
	}
	if a.preview != nil && a.previewWorkspace == workspace {
		if done != nil {
			done(a.preview, nil)
		}
		return
	}
	if a.previewLoading && a.previewWorkspace == workspace {
		if done != nil {
			a.previewWaiters = append(a.previewWaiters, done)
		}
		return
	}
	a.startPreview(workspace, done)
}

// startPreview 切换或启动工作区预览客户端；旧工作区的请求以错误结束。
func (a *app) startPreview(workspace string, done previewWaiter) {
	a.previewGen++
	gen := a.previewGen
	if a.previewLoading {
		a.failPreviewWaiters(errors.New("工作区已切换，请重试"))
	}
	if a.preview != nil {
		closeClient(a.preview)
		a.preview = nil
	}
	a.previewWorkspace = workspace
	a.previewLoading = true
	a.previewError = nil
	a.previewWaiters = nil
	if done != nil {
		a.previewWaiters = append(a.previewWaiters, done)
	}
	if a.factory == nil {
		a.finishPreview(gen, nil, errors.New("缺少 RPC 客户端工厂"))
		return
	}
	launch := session.Launch{Ephemeral: true}
	if a.win == nil {
		client, err := a.factory(workspace, "", launch)
		a.finishPreview(gen, client, err)
		return
	}
	go func() {
		client, err := a.factory(workspace, "", launch)
		a.update(func() { a.finishPreview(gen, client, err) })
	}()
}

// finishPreview 应用预览客户端启动结果；过期结果直接关闭。
func (a *app) finishPreview(gen uint64, client session.Client, err error) {
	if gen != a.previewGen || a.closed.Load() {
		closeClient(client)
		return
	}
	a.previewLoading = false
	if err != nil {
		a.preview = nil
		a.previewError = err
		a.failPreviewWaiters(err)
		return
	}
	a.preview = client
	a.drainPreviewEvents(client)
	waiters := a.previewWaiters
	a.previewWaiters = nil
	for _, waiter := range waiters {
		waiter(client, nil)
	}
}

// failPreviewWaiters 让等待中的请求结束，避免界面一直停在加载中。
func (a *app) failPreviewWaiters(err error) {
	waiters := a.previewWaiters
	a.previewWaiters = nil
	for _, waiter := range waiters {
		waiter(nil, err)
	}
}

// closePreview 关闭预览客户端并让在途请求失效。
func (a *app) closePreview() {
	a.previewGen++
	a.failPreviewWaiters(errors.New("工作区已关闭"))
	if a.preview != nil {
		closeClient(a.preview)
		a.preview = nil
	}
	a.previewWorkspace = ""
	a.previewLoading = false
	a.previewError = nil
	a.previewWaiters = nil
}

// dropPreview 在指定预览客户端出错后丢弃它，让下一次请求重新启动进程。
func (a *app) dropPreview(client session.Client) {
	if a.preview != client {
		return
	}
	a.closePreview()
}

// drainPreviewEvents 丢弃预览客户端的事件；它从不发送提示词，事件只有扩展启动状态。
func (a *app) drainPreviewEvents(client session.Client) {
	events := client.Events()
	if events == nil {
		return
	}
	go func() {
		for range events {
		}
	}()
}

// loadDraftPreview 用预览客户端补齐新会话的模型、思考强度与技能命令。
func (a *app) loadDraftPreview(c *chat) {
	if c == nil || c.discarded.Load() || c.sessionPath != "" || c.client != nil {
		return
	}
	a.ensurePreview(c.workspace, func(client session.Client, err error) {
		if err != nil || client == nil || c.discarded.Load() {
			return
		}
		a.loadPreviewData(c, client)
	})
}

// loadPreviewData 拉取预览快照与命令；已有聊天客户端时不覆盖会话状态。
func (a *app) loadPreviewData(c *chat, client session.Client) {
	if a.win == nil {
		snap, err := client.Attach(context.Background())
		if err != nil {
			a.dropPreview(client)
			return
		}
		a.applyPreviewSnapshot(c, client, snap)
		a.loadPreviewCommands(c, client)
		return
	}
	go func() {
		snap, err := client.Attach(context.Background())
		if err != nil {
			a.update(func() { a.dropPreview(client) })
			return
		}
		a.update(func() { a.applyPreviewSnapshot(c, client, snap) })
	}()
	if a.preview == client {
		a.loadPreviewCommands(c, client)
	}
}

// applyPreviewSnapshot 把预览快照应用到草稿；默认模型只在用户尚未选择时设置。
func (a *app) applyPreviewSnapshot(c *chat, client session.Client, snap session.Snapshot) {
	if c == nil || c.discarded.Load() || c.client != nil || a.preview != client {
		return
	}
	if len(snap.Models) > 0 {
		if c.pendingModel == nil && c.launch.Model == "" {
			c.models = append([]session.Model(nil), snap.Models...)
			c.model = 0
			if index := modelIndexOf(c.models, snap.Meta.Provider, snap.Meta.Model); index >= 0 {
				c.model = index
			}
		} else if len(c.models) == 0 {
			c.models = append([]session.Model(nil), snap.Models...)
		}
		a.knownModels = append([]session.Model(nil), snap.Models...)
	}
	if c.state.ThinkingLevel == "" {
		c.state.ThinkingLevel = snap.Meta.ThinkingLevel
	}
	a.refresh()
}

// loadPreviewCommands 用预览客户端补载技能与扩展命令。
func (a *app) loadPreviewCommands(c *chat, client session.Client) {
	if a.win == nil {
		commands, err := client.Commands(context.Background())
		if err != nil {
			c.commandsLoaded = true
			a.dropPreview(client)
			return
		}
		a.applyPreviewCommands(c, client, commands)
		return
	}
	go func() {
		commands, err := client.Commands(context.Background())
		a.update(func() {
			if err != nil {
				c.commandsLoaded = true
				a.dropPreview(client)
				return
			}
			a.applyPreviewCommands(c, client, commands)
		})
	}()
}

// applyPreviewCommands 合并内置命令与预览命令，并标记已加载。
func (a *app) applyPreviewCommands(c *chat, client session.Client, commands []session.Command) {
	if c == nil || c.discarded.Load() || c.client != nil || a.preview != client {
		return
	}
	c.commands = mergeCommands(commands)
	c.commandsLoaded = true
	a.refresh()
}
