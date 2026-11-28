package sessionui

import (
	"strings"

	"seed-desktop/internal/domain"
)

// ReplyText 返回助手块所属整轮回复的助手正文：从该块向前到上一条用户消息，
// 向后到下一条用户消息，拼接其中所有非空助手文本；思考与工具内容不参与。
func ReplyText(blocks []domain.Block, id string) string {
	index := BlockIndex(blocks, id)
	if index < 0 {
		return ""
	}
	start := index
	for start > 0 && blocks[start-1].Kind != domain.BlockUser {
		start--
	}
	end := index + 1
	for end < len(blocks) && blocks[end].Kind != domain.BlockUser {
		end++
	}
	parts := make([]string, 0, end-start)
	for i := start; i < end; i++ {
		if blocks[i].Kind != domain.BlockAssistant {
			continue
		}
		if text := strings.TrimSpace(blocks[i].Text); text != "" {
			parts = append(parts, text)
		}
	}
	return strings.Join(parts, "\n\n")
}
