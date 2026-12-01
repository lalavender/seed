package ui

import (
	"strings"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/mention"
	"seed-desktop/internal/ui/components"
)

// mentionState 是会话输入框的 @ 候选缓存与选中项。
type mentionState struct {
	// workspace 是已索引的工作区；切换会话工作区后需要重新索引。
	workspace string
	entries   []mention.Entry
	loaded    bool
	loading   bool
	// query 是上次投影时的查询，用于在查询变化时重置选中项。
	query string
	// dismissed 是用户按 Esc 关闭的查询；查询变化后重新显示。
	dismissed    string
	hasDismissed bool
	// wasActive 记录上一帧是否处于 @ 输入；重新打开时刷新索引以纳入新文件。
	wasActive bool
	selected  int
	list      myui.ListState
}

// mentionView 把草稿末尾的 @ 查询投影为候选弹层；未激活或没有匹配时返回 nil。
func (a *app) mentionView(c *chat) *components.MentionView {
	query, _, active := mention.Token(c.draft)
	if !active {
		c.mention.wasActive = false
		return nil
	}
	if c.mention.workspace != c.workspace {
		c.mention = mentionState{workspace: c.workspace}
	}
	if !c.mention.wasActive {
		c.mention.wasActive = true
		a.refreshMentions(c)
	}
	if c.mention.hasDismissed && query == c.mention.dismissed {
		return nil
	}
	c.mention.hasDismissed = false
	if !c.mention.loaded {
		return nil
	}
	if c.mention.query != query {
		c.mention.query = query
		c.mention.selected = 0
		c.mention.list = myui.ListState{}
	}
	rows := mention.Match(c.mention.entries, query, mention.MaxRows+1)
	more := len(rows) > mention.MaxRows
	if more {
		rows = rows[:mention.MaxRows]
	}
	if len(rows) == 0 {
		c.mention.selected = 0
		return nil
	}
	if c.mention.selected >= len(rows) {
		c.mention.selected = len(rows) - 1
	}
	view := &components.MentionView{
		Rows:     make([]components.MentionRow, len(rows)),
		Selected: c.mention.selected,
		List:     &c.mention.list,
		More:     more,
	}
	c.mention.list.Key = func(i int) any { return view.Rows[i].Path }
	for i, entry := range rows {
		name, detail := splitMentionPath(entry.Path)
		if entry.Dir {
			name += "/"
		}
		view.Rows[i] = components.MentionRow{
			Name:   name,
			Path:   entry.Path,
			Detail: detail,
			Dir:    entry.Dir,
		}
	}
	return view
}

// refreshMentions 异步重建工作区索引；已有条目保留到新索引就绪。
func (a *app) refreshMentions(c *chat) {
	if c.mention.loading {
		return
	}
	c.mention.loading = true
	workspace := c.workspace
	go func() {
		entries, _ := mention.Load(workspace)
		a.update(func() {
			if c.discarded.Load() || c.mention.workspace != workspace {
				return
			}
			c.mention.loading = false
			c.mention.entries = entries
			c.mention.loaded = true
			a.refresh()
		})
	}()
}

// pickMention 把选中候选插入给定文本并返回结果；目录保留斜杠以便继续补全。
// text 来自按键时的编辑器内容，可能比草稿绑定值更新；index 小于零时使用当前选中项。
func (a *app) pickMention(c *chat, text string, index int) string {
	rows := a.mentionRows(c, text)
	if index < 0 {
		index = c.mention.selected
	}
	if index < 0 || index >= len(rows) {
		return text
	}
	result := mention.Apply(text, rows[index])
	c.draft = result
	c.mention.query = ""
	c.mention.dismissed = ""
	c.mention.hasDismissed = false
	c.mention.selected = 0
	c.mention.list = myui.ListState{}
	a.refresh()
	return result
}

// moveMention 在候选中移动选中项并夹在两端。text 来自按键时的编辑器内容，
// 查询变化时先同步到新结果并重置选中项，避免按键与界面刷新之间的偏差。
func (a *app) moveMention(c *chat, text string, delta int) {
	query, _, active := mention.Token(text)
	if !active {
		return
	}
	if c.mention.query != query {
		c.mention.query = query
		c.mention.selected = 0
		c.mention.list = myui.ListState{}
	}
	rows := mention.Match(c.mention.entries, query, mention.MaxRows)
	if len(rows) == 0 {
		return
	}
	c.mention.selected = min(max(c.mention.selected+delta, 0), len(rows)-1)
	c.mention.list.ScrollIntoView(c.mention.selected)
	a.refresh()
}

// dismissMention 关闭给定文本对应的 @ 候选；同一查询在再次修改前保持关闭。
func (a *app) dismissMention(c *chat, text string) {
	query, _, active := mention.Token(text)
	if !active {
		return
	}
	c.mention.dismissed = query
	c.mention.hasDismissed = true
	c.mention.selected = 0
	a.refresh()
}

// mentionRows 返回给定草稿对应的候选，与 mentionView 使用同一查询。
func (a *app) mentionRows(c *chat, text string) []mention.Entry {
	if !c.mention.loaded {
		return nil
	}
	query, _, active := mention.Token(text)
	if !active {
		return nil
	}
	return mention.Match(c.mention.entries, query, mention.MaxRows)
}

// splitMentionPath 把相对路径拆成末段名称与父目录。
func splitMentionPath(path string) (name, detail string) {
	if index := strings.LastIndexByte(path, '/'); index >= 0 {
		return path[index+1:], path[:index]
	}
	return path, ""
}
