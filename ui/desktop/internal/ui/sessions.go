package ui

import (
	"context"
	"fmt"
	myui "github.com/egoist/mygo/ui"
	"os"
	"strings"

	"seed-desktop/internal/session"
	sessionui "seed-desktop/internal/ui/components/session"

	"github.com/egoist/mygo"

	"seed-desktop/internal/domain"
)

func (a *app) refresh() {
	if a.win != nil {
		a.win.Invalidate()
	}
}

func (a *app) findChat(id string) *chat {
	for _, c := range a.chats {
		if c.id == id {
			return c
		}
	}
	return nil
}

// selectSession 切换侧栏会话并清掉子agent 详情页标记。
func (a *app) selectSession(id string) {
	a.plugins.Close()
	a.dropPending()
	if target := a.findChat(id); target != nil {
		target.subagentOpenID = ""
	}
	a.selected = id
	a.touchClient(a.current())
	a.trimClients()
	a.refresh()
}

// loadHistory 在后台读取会话文件并渲染；没有 RPC 客户端时也能显示历史。
func (a *app) loadHistory(c *chat) {
	if c == nil || c.client != nil || !c.seed || c.sessionPath == "" || c.historyLoaded ||
		a.win == nil || a.closed.Load() || a.updating.Load() {
		return
	}
	c.historyLoaded = true
	path := c.sessionPath
	go func() {
		history, err := session.ReadHistory(path)
		if err != nil {
			return
		}
		a.update(func() { a.applyHistory(c, path, history) })
	}()
}

// applyHistory 把本地会话文件投影到空闲会话；已有客户端或路径变化时丢弃。
func (a *app) applyHistory(c *chat, path string, history session.History) {
	if c == nil || c.discarded.Load() || c.client != nil || c.sessionPath != path {
		return
	}
	if len(c.state.Blocks) == 0 {
		c.state = domain.Restore(history.Messages)
		if len(c.history) == 0 {
			c.history = historyFromBlocks(c.state.Blocks)
			c.historyIndex = -1
			c.historyDraft = ""
		}
	}
	if (c.state.Title == "" || placeholderTitle(c.state.Title)) && history.Title != "" {
		c.title = history.Title
		c.state.Title = history.Title
	}
	if c.state.ThinkingLevel == "" && history.ThinkingLevel != "" {
		c.state.ThinkingLevel = history.ThinkingLevel
	}
	if history.Model != nil {
		if len(c.models) == 0 {
			c.models = []session.Model{*history.Model}
			c.model = 0
		} else if index := modelIndexOf(c.models, history.Model.Provider, history.Model.ID); index >= 0 {
			c.model = index
		}
	}
	a.refresh()
}

func (a *app) toggleSessionPin(id string) {
	a.side.PinnedSessions[id] = !a.side.PinnedSessions[id]
	a.saveConfig()
	a.refresh()
}

// startPending 打开新会话草稿：不进入侧栏，发送首条消息时才落库。
func (a *app) startPending(workspace string) {
	if a.updating.Load() {
		return
	}
	if cur := a.current(); cur != nil && cur.workspace == workspace &&
		len(cur.state.Blocks) == 0 && !a.busy(cur) {
		if !a.previewLoading && (len(cur.models) == 0 || !cur.commandsLoaded) {
			a.previewError = nil
			a.loadDraftPreview(cur)
		}
		a.refresh()
		return
	}
	a.dropPending()
	a.pending = a.newDraftChat(workspace)
	a.previewError = nil
	a.loadDraftPreview(a.pending)
	a.refresh()
}

// drainNotices 把扩展 notify 以 Toast 呈现到桌面端；每帧构建时消费一次。
func (a *app) drainNotices(uiCtx *myui.Context, c *chat) {
	if c == nil || len(c.state.Notifications) == 0 {
		return
	}
	for _, notice := range c.state.Notifications {
		uiCtx.AddToast(myui.Toast{Title: notice.Text, Type: notice.Type})
	}
	c.state.Notifications = nil
}

// runGoalCommand 直接向会话发送 /goal 命令，不覆盖用户草稿，生成中也可发送。
func (a *app) runGoalCommand(c *chat, text string) {
	if c == nil || text == "" {
		return
	}
	a.adoptPending(c)
	a.dispatchCommand(c, text)
}

// dispatchCommand 发送纯扩展命令：不进入生成态，也不被生成中的会话拒绝。
func (a *app) dispatchCommand(c *chat, text string) {
	client := c.client
	if client == nil {
		return
	}
	go func() {
		if err := client.Prompt(context.Background(), session.Prompt{Text: text}); err != nil {
			a.update(func() { a.fail(c, fmt.Errorf("发送命令：%w", err)) })
		}
	}()
}

// adoptPending 把草稿会话落入侧栏并选中；对非草稿会话无效果。
func (a *app) adoptPending(c *chat) {
	if c == nil || c != a.pending {
		return
	}
	a.pending = nil
	a.chats = append([]*chat{c}, a.chats...)
	a.selected = c.id
	a.rememberWorkspace(c.workspace)
}

func (a *app) toggleSessionArchive(id string) {
	if a.side.Archived[id] {
		delete(a.side.Archived, id)
	} else {
		a.side.Archived[id] = true
		if a.selected == id {
			a.selectVisibleNeighbor(id)
		}
	}
	a.saveConfig()
	a.refresh()
}

func (a *app) selectVisibleNeighbor(exclude string) {
	for _, c := range a.chats {
		if c.id != exclude && !a.side.Archived[c.id] {
			a.selected = c.id
			return
		}
	}
}

func (a *app) beginSessionRename(id string) {
	c := a.findChat(id)
	if c == nil {
		return
	}
	a.side.RenameOpen = true
	a.side.RenameKind = "session"
	a.side.RenameTarget = id
	a.side.RenameDraft = c.displayTitle()
	a.refresh()
}

func (a *app) confirmRename() {
	name := strings.TrimSpace(a.side.RenameDraft)
	a.side.RenameOpen = false
	if name != "" {
		switch a.side.RenameKind {
		case "project":
			a.side.Aliases[a.side.RenameTarget] = name
			a.saveConfig()
		case "session":
			if c := a.findChat(a.side.RenameTarget); c != nil {
				a.renameSession(c, name)
			}
		}
	}
	a.refresh()
}

// renameSession 乐观更新标题，异步同步到 seed；失败时回退并提示。
func (a *app) renameSession(c *chat, name string) {
	if name == "" || name == c.displayTitle() {
		return
	}
	req := &renameRequest{name: name, prevTitle: c.title, prevStateTitle: c.state.Title}
	c.title = name
	c.state.Title = name
	if c.client == nil {
		a.ensure(c)
		if c.connecting {
			c.pendingRename = req
			return
		}
		c.title = req.prevTitle
		c.state.Title = req.prevStateTitle
		return
	}
	a.sendRename(c, req)
}

// sendRename 异步发送重命名命令；失败回退标题。
func (a *app) sendRename(c *chat, req *renameRequest) {
	client := c.client
	if client == nil {
		return
	}
	go func() {
		if err := client.Rename(context.Background(), req.name); err != nil {
			a.update(func() {
				c.title = req.prevTitle
				c.state.Title = req.prevStateTitle
				a.fail(c, fmt.Errorf("重命名会话：%w", err))
			})
		}
	}()
}

func (a *app) cancelRename() {
	a.side.RenameOpen = false
	a.refresh()
}

func (a *app) deleteSession(id string) {
	c := a.findChat(id)
	if c == nil {
		return
	}
	result, err := mygo.Dialog.Message(mygo.MessageOptions{
		Parent:             a.win,
		Title:              "删除会话",
		Message:            "确定删除「" + c.displayTitle() + "」？",
		Buttons:            []string{"取消", "删除"},
		DefaultButton:      0,
		CancelButton:       0,
		DestructiveButtons: []int{1},
	})
	if err != nil || result.Button != 1 {
		return
	}
	if c.client != nil {
		_ = c.client.Close()
		c.client = nil
		c.attached = false
	}
	c.panel.CloseTerminal()
	if err := sessionui.DeleteSessionFile(c.sessionPath); err != nil {
		mygo.Dialog.Error("删除会话失败", err.Error())
		a.refresh()
		return
	}
	for i, other := range a.chats {
		if other.id == id {
			a.chats = append(a.chats[:i], a.chats[i+1:]...)
			break
		}
	}
	delete(a.side.PinnedSessions, id)
	delete(a.side.Archived, id)
	a.saveConfig()
	if a.selected == id {
		a.selected = ""
		a.selectVisibleNeighbor("")
		if a.selected == "" && len(a.chats) > 0 {
			a.selected = a.chats[0].id
		}
		if a.selected == "" {
			a.startPending(c.workspace)
			return
		}
	}
	a.refresh()
}

func (a *app) exportSession(id string) {
	if c := a.findChat(id); c != nil {
		a.exportChat(c, "")
	}
}

// exportChat 把会话写成 Markdown；path 为空时打开保存对话框。
func (a *app) exportChat(c *chat, path string) {
	if path == "" {
		safeName := strings.NewReplacer("/", "-", "\\", "-", ":", "-").Replace(c.displayTitle())
		if safeName == "" {
			safeName = "session"
		}
		selected, err := mygo.Dialog.Save(mygo.SaveDialogOptions{
			Parent:      a.win,
			Title:       "导出会话",
			DefaultPath: safeName + ".md",
			Filters: []mygo.FileFilter{
				{Name: "Markdown", Extensions: []string{"md"}},
			},
		})
		if err != nil || selected == "" {
			return
		}
		path = selected
	}
	if err := os.WriteFile(path, []byte(sessionMarkdown(c)), 0o644); err != nil {
		a.fail(c, fmt.Errorf("导出失败：%w", err))
		return
	}
	a.notice(c, "已导出会话到："+path)
}

// sessionMarkdown 把当前转录渲染为可保存的 Markdown。
func sessionMarkdown(c *chat) string {
	var b strings.Builder
	fmt.Fprintf(&b, "# %s\n\n", c.displayTitle())
	for _, block := range c.state.Blocks {
		switch block.Kind {
		case domain.BlockUser:
			fmt.Fprintf(&b, "## 用户\n\n%s\n\n", block.Text)
		case domain.BlockAssistant:
			fmt.Fprintf(&b, "## seed\n\n%s\n\n", block.Text)
		case domain.BlockThinking:
			fmt.Fprintf(&b, "<details><summary>思考</summary>\n\n%s\n\n</details>\n\n", block.Text)
		case domain.BlockTool:
			fmt.Fprintf(&b, "### 工具 · %s\n\n```\n%s\n```\n\n", block.ToolName, block.ToolOutput)
		case domain.BlockNotice, domain.BlockError:
			fmt.Fprintf(&b, "> %s\n\n", block.Text)
		}
	}
	return b.String()
}
