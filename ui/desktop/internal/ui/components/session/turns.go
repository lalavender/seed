// Package sessionui 实现中间会话区的纯逻辑：轮次刻度、跳转请求、整轮回复复制与
// 会话文件清理。界面状态仍由 ui.app 持有，这里只处理数据与滚动指令。
package sessionui

import (
	"seed-desktop/internal/domain"
	"seed-desktop/internal/ui/components"
)

// Turns 把每条用户消息投影为左缘刻度栏的一项；Row 是投影后转录行的下标。
func Turns(blocks []domain.Block) []components.Turn {
	return TurnsFromRows(components.TranscriptRows(blocks))
}

// TurnsFromRows 从转录行中挑出用户消息，Row 是行下标。
func TurnsFromRows(rows []components.TranscriptRow) []components.Turn {
	turns := make([]components.Turn, 0)
	for i, row := range rows {
		if row.Kind == components.RowUser {
			turns = append(turns, components.Turn{ID: row.Block.ID, Row: i})
		}
	}
	return turns
}
