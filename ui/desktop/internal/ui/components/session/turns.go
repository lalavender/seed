// Package sessionui 实现中间会话区的纯逻辑：轮次刻度、跳转请求、整轮回复复制与
// 会话文件清理。界面状态仍由 ui.app 持有，这里只处理数据与滚动指令。
package sessionui

import (
	"seed-desktop/internal/domain"
	"seed-desktop/internal/ui/components"
)

// Turns 把每条用户消息投影为左缘刻度栏的一项；Row 是它在转录中的行号。
func Turns(blocks []domain.Block) []components.Turn {
	turns := make([]components.Turn, 0)
	for i, b := range blocks {
		if b.Kind == domain.BlockUser {
			turns = append(turns, components.Turn{ID: b.ID, Row: i})
		}
	}
	return turns
}
