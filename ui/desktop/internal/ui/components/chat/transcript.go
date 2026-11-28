// Package chat 渲染中间会话面板：标题栏、转录、消息刻度与输入区。
package chat

import (
	"strings"
	"time"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
)

// Transcript 渲染有序块列表，并保持滚动跟随末尾。
func Transcript(c *myui.Context, m components.Model) {
	m.Current.List.Key = func(i int) any { return m.Current.Blocks[i].ID }
	m.Current.List.FollowEnd = true
	// 跟随用短时缓出曲线而不是弹簧：工具输出每 100ms 一批到达，弹簧在换目标时
	// 保留速度，连续增长会积累动量、在结束收起时过冲，看起来像弹跳；曲线每次从
	// 当前位置重新缓出，增量小、贴住内容，呈现为持续平滑的增长。
	follow := myui.Animation{Duration: 150 * time.Millisecond}
	m.Current.List.FollowAnimation = &follow
	myui.List(c, m.Current.List, len(m.Current.Blocks), func(i int) {
		blockRow(c, m, m.Current.Blocks[i])
	}).Grow(1).FillHeight().Padding(26, 24).Gap(30).Justify(myui.Start)
}

// blockRow 按块类型分发到对应消息组件。
func blockRow(c *myui.Context, m components.Model, b domain.Block) {
	switch b.Kind {
	case domain.BlockUser:
		userMessage(c, m, b)
	case domain.BlockAssistant:
		if strings.TrimSpace(b.Text) == "" {
			return
		}
		assistantMessage(c, m, b)
	case domain.BlockThinking:
		thinkingBlock(c, m, b)
	case domain.BlockTool:
		toolBlock(c, m, b)
	case domain.BlockNotice:
		noticeMessage(c, b, m.Palette)
	case domain.BlockError:
		errorMessage(c, b, m.Palette)
	}
}
