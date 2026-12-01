package ui

import (
	"strings"

	"seed-desktop/internal/domain"
)

// inputHistoryLimit 是每个会话保留的输入历史条数。
const inputHistoryLimit = 100

// navigateHistory 在输入历史中前后移动：delta 小于零向上取更旧的输入，
// 大于零向下取更新的输入。atStart 表示光标在输入框开头，允许用已有草稿开始浏览。
// 返回是否由历史处理以及要写回输入框的文本。
func (a *app) navigateHistory(c *chat, text string, delta int, atStart bool) (string, bool) {
	if len(c.history) == 0 {
		return text, false
	}
	// 浏览历史时编辑了内容：退出浏览，把当前文本视为新草稿。
	if c.historyIndex >= 0 {
		if c.historyIndex >= len(c.history) || text != c.history[c.historyIndex] {
			c.historyIndex = -1
			c.historyDraft = ""
		}
	}
	switch {
	case delta < 0:
		if c.historyIndex < 0 {
			if strings.TrimSpace(text) != "" && !atStart {
				return text, false
			}
			c.historyDraft = text
			c.historyIndex = 0
		} else {
			c.historyIndex = min(c.historyIndex+1, len(c.history)-1)
		}
		return c.history[c.historyIndex], true
	case delta > 0:
		if c.historyIndex < 0 {
			return text, false
		}
		if c.historyIndex > 0 {
			c.historyIndex--
			return c.history[c.historyIndex], true
		}
		c.historyIndex = -1
		draft := c.historyDraft
		c.historyDraft = ""
		return draft, true
	}
	return text, false
}

// recordHistory 把发送的文本加入历史；与最近一条相同时不重复。
func (a *app) recordHistory(c *chat, text string) {
	text = strings.TrimSpace(text)
	if text == "" {
		return
	}
	c.historyIndex = -1
	c.historyDraft = ""
	if len(c.history) > 0 && c.history[0] == text {
		return
	}
	c.history = append([]string{text}, c.history...)
	if len(c.history) > inputHistoryLimit {
		c.history = c.history[:inputHistoryLimit]
	}
}

// historyFromBlocks 从转录中的用户消息生成历史，最近的在前。
func historyFromBlocks(blocks []domain.Block) []string {
	history := make([]string, 0)
	for i := len(blocks) - 1; i >= 0; i-- {
		if blocks[i].Kind != domain.BlockUser {
			continue
		}
		text := strings.TrimSpace(blocks[i].Text)
		if text == "" {
			continue
		}
		if len(history) > 0 && history[len(history)-1] == text {
			continue
		}
		history = append(history, text)
		if len(history) >= inputHistoryLimit {
			break
		}
	}
	return history
}
