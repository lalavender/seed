package ui

import (
	"context"
	"strings"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
)

// loadCatalog 在后台拉取工作区历史会话并填充侧栏。
func (a *app) loadCatalog(workspace string, selectLatest bool) {
	if a.catalog == nil {
		return
	}
	entries, err := a.catalog(context.Background(), workspace)
	if a.closed.Load() {
		return
	}
	a.win.Update(func() {
		if err != nil {
			a.showCatalogError(err)
			return
		}
		a.applySessions(workspace, entries, selectLatest)
	})
}

// applySessions 用该工作区的真实会话替换侧栏；启动工作区未动过的草稿让位给最近会话。
func (a *app) applySessions(workspace string, entries []session.Entry, selectLatest bool) {
	if !a.side.HasWorkspace(workspace) {
		return
	}
	entries = parentEntries(entries)
	others := make([]*chat, 0, len(a.chats))
	for _, c := range a.chats {
		if c.workspace != workspace {
			others = append(others, c)
		}
	}
	fresh := make([]*chat, 0, len(entries))
	for _, entry := range entries {
		fresh = append(fresh, chatFromEntry(entry, workspace))
	}
	a.chats = append(fresh, others...)
	if selectLatest && a.pending != nil && a.selected == "" && len(fresh) > 0 &&
		untouchedDraft(a.pending) {
		a.dropPending()
		a.selected = fresh[0].id
	}
	a.refresh()
	if a.plugins.Open {
		a.loadPlugins() // 草稿可能刚被真实会话替换，插件页要跟着重新附着
	}
}

// refreshWorkspace 附着后重新拉取工作区会话并合并进侧栏。
func (a *app) refreshWorkspace(workspace string) {
	if a.catalog == nil || a.updating.Load() {
		return
	}
	entries, err := a.catalog(context.Background(), workspace)
	if a.closed.Load() || err != nil {
		return
	}
	a.win.Update(func() {
		a.mergeSessions(workspace, entries)
	})
}

// mergeSessions 按会话文件或 ID 合并目录结果：已连接会话保留原对象，新会话追加到前面。
func (a *app) mergeSessions(workspace string, entries []session.Entry) {
	if !a.side.HasWorkspace(workspace) {
		return
	}
	entries = parentEntries(entries)
	byPath := map[string]*chat{}
	byID := map[string]*chat{}
	for _, c := range a.chats {
		if c.workspace != workspace {
			continue
		}
		if c.sessionPath != "" {
			byPath[c.sessionPath] = c
		}
		byID[c.id] = c
	}
	matched := map[*chat]bool{}
	var lead []*chat
	ordered := make([]*chat, 0, len(entries))
	for _, entry := range entries {
		existing := byPath[entry.Path]
		if existing == nil {
			existing = byID[entry.ID]
		}
		if existing != nil {
			existing.sessionPath = entry.Path
			if existing.state.Title == "" && !placeholderTitle(entry.Title) {
				existing.title = entry.Title
				existing.state.Title = entry.Title
			}
			ordered = append(ordered, existing)
			matched[existing] = true
			continue
		}
		c := chatFromEntry(entry, workspace)
		ordered = append(ordered, c)
	}
	for _, c := range a.chats {
		if c.workspace != workspace || matched[c] {
			continue
		}
		lead = append(lead, c)
	}
	merged := make([]*chat, 0, len(lead)+len(ordered)+len(a.chats))
	merged = append(merged, lead...)
	merged = append(merged, ordered...)
	for _, c := range a.chats {
		if c.workspace != workspace {
			merged = append(merged, c)
		}
	}
	a.chats = merged
	a.refresh()
}

// chatFromEntry 用目录元数据创建会话；最后使用的模型先占一个标签，
// 完整模型列表等首次附着时再补齐。
func chatFromEntry(entry session.Entry, workspace string) *chat {
	c := newChat(entry.ID, entry.Title, workspace, 0, true)
	c.sessionPath = entry.Path
	if entry.ModelProvider != "" && entry.ModelID != "" {
		c.models = []session.Model{{Provider: entry.ModelProvider, ID: entry.ModelID}}
	}
	return c
}

// parentEntries 只保留用户可见的会话：parentSessionKind 非空的是内部子会话，
// 只出现在父会话的标题栏里；fork 与旧数据的 kind 为空，照常显示。
func parentEntries(entries []session.Entry) []session.Entry {
	kept := make([]session.Entry, 0, len(entries))
	for _, entry := range entries {
		if entry.ParentSessionKind != "" {
			continue
		}
		kept = append(kept, entry)
	}
	return kept
}

// showCatalogError 把加载失败显示在当前转录里。
func (a *app) showCatalogError(err error) {
	current := a.current()
	if current == nil {
		return
	}
	current.state = domain.Reduce(current.state, domain.NoticeRaised{
		Text:  "会话列表加载失败：" + err.Error(),
		Error: true,
	})
	a.refresh()
}

// placeholderTitle 报告标题是否为占位文本。
func placeholderTitle(title string) bool {
	switch strings.TrimSpace(title) {
	case "", "未命名会话", "(no messages)":
		return true
	}
	return false
}

// untouchedDraft 报告草稿是否尚未输入且没有消息。
func untouchedDraft(c *chat) bool {
	return strings.TrimSpace(c.draft) == "" && len(c.state.Blocks) == 0 && !c.waiting
}
