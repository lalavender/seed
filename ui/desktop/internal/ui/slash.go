package ui

import (
	"strings"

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

// slashView 把光标所在斜杠查询投影为候选弹层；未激活或已关闭时返回 nil。
func (a *app) slashView(c *chat) *components.SlashView {
	query, active := components.SlashQueryAt(c.draft, c.cursor)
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

// setCursor 记录输入框光标位置（rune 偏移），供斜杠查询使用。
// 输入框回报位置后清除补全留下的待应用光标。
func (a *app) setCursor(c *chat, pos int) {
	if c == nil {
		return
	}
	c.pendingCursor = nil
	if c.cursor == pos {
		return
	}
	c.cursor = pos
	a.refresh()
}

// moveSlash 在候选间移动选中项；text 来自按键时的编辑器内容，查询变化时先同步。
func (a *app) moveSlash(c *chat, text string, delta int) {
	query, active := components.SlashQueryAt(text, c.cursor)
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

// pickSlash 把选中命令替换到斜杠片段并返回结果；没有候选时返回空串。
func (a *app) pickSlash(c *chat, text string) string {
	start, end, query, active := components.SlashTokenAt(text, c.cursor)
	if !active {
		return ""
	}
	a.syncSlashQuery(c, query)
	matches := components.SlashMatches(c.commands, query)
	if len(matches) == 0 {
		return ""
	}
	index := min(max(c.slash.selected, 0), len(matches)-1)
	command := "/" + matches[index].Name + " "
	result := text[:start] + command + text[end:]
	if components.SlashTokenPrepends(text, start) {
		result = command + strings.TrimSpace(text[:start]) + text[end:]
	}
	c.draft = result
	cursor := len([]rune(result))
	c.cursor = cursor
	c.pendingCursor = &cursor
	c.slash.selected = 0
	a.refresh()
	return result
}

// insertCommand 处理候选点击；保留斜杠片段之前的草稿。
func (a *app) insertCommand(c *chat, name string) {
	start, end, _, active := components.SlashTokenAt(c.draft, c.cursor)
	if !active {
		c.draft = "/" + name + " "
	} else if components.SlashTokenPrepends(c.draft, start) {
		c.draft = "/" + name + " " + strings.TrimSpace(c.draft[:start]) + c.draft[end:]
	} else {
		c.draft = c.draft[:start] + "/" + name + " " + c.draft[end:]
	}
	cursor := len([]rune(c.draft))
	c.cursor = cursor
	c.pendingCursor = &cursor
	c.slash.selected = 0
	a.refresh()
}

// dismissSlash 关闭当前斜杠查询；同一查询在再次修改前保持关闭。
func (a *app) dismissSlash(c *chat, text string) {
	query, active := components.SlashQueryAt(text, c.cursor)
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
