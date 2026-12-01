package ui

import (
	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

// slashState 是斜杠命令候选的查询、选中项与滚动位置。
type slashState struct {
	query string
	// dismissed 是用户按 Esc 关闭的查询；查询变化后重新显示。
	dismissed    string
	hasDismissed bool
	selected     int
	list         myui.ListState
}

// slashView 把草稿开头的斜杠查询投影为候选弹层；未激活或已关闭时返回 nil。
func (a *app) slashView(c *chat) *components.SlashView {
	query, active := components.SlashQuery(c.draft)
	if !active {
		c.slash = slashState{}
		return nil
	}
	if c.slash.query != query {
		c.slash = slashState{query: query}
	}
	if c.slash.hasDismissed && c.slash.dismissed == query {
		return nil
	}
	return &components.SlashView{Selected: &c.slash.selected, List: &c.slash.list}
}

// moveSlash 在候选间移动选中项；text 来自按键时的编辑器内容，查询变化时先同步。
func (a *app) moveSlash(c *chat, text string, delta int) {
	query, active := components.SlashQuery(text)
	if !active {
		return
	}
	a.syncSlashQuery(c, query)
	matches := components.SlashMatches(c.commands, query)
	if len(matches) == 0 {
		return
	}
	c.slash.selected = min(max(c.slash.selected+delta, 0), len(matches)-1)
	c.slash.list.ScrollIntoView(c.slash.selected)
	a.refresh()
}

// pickSlash 把选中命令插入草稿并返回结果；没有候选时返回空串。
func (a *app) pickSlash(c *chat, text string) string {
	query, active := components.SlashQuery(text)
	if !active {
		return ""
	}
	a.syncSlashQuery(c, query)
	matches := components.SlashMatches(c.commands, query)
	if len(matches) == 0 {
		return ""
	}
	index := min(max(c.slash.selected, 0), len(matches)-1)
	result := "/" + matches[index].Name + " "
	c.draft = result
	c.slash.selected = 0
	a.refresh()
	return result
}

// dismissSlash 关闭当前斜杠查询；同一查询在再次修改前保持关闭。
func (a *app) dismissSlash(c *chat, text string) {
	query, active := components.SlashQuery(text)
	if !active {
		return
	}
	c.slash.query = query
	c.slash.dismissed = query
	c.slash.hasDismissed = true
	c.slash.selected = 0
	a.refresh()
}

// syncSlashQuery 在查询变化时重置选中项与滚动位置。
func (a *app) syncSlashQuery(c *chat, query string) {
	if c.slash.query == query {
		return
	}
	c.slash.query = query
	c.slash.selected = 0
	c.slash.list = myui.ListState{}
	c.slash.hasDismissed = false
	c.slash.dismissed = ""
}
