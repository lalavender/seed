// Package chat 渲染中间会话面板：标题栏、转录、消息刻度与输入区。
package chat

import (
	"time"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

// Transcript 渲染主会话转录：空列表显示欢迎页，否则渲染转录列表。
func Transcript(c *myui.Context, m components.Model) {
	if len(m.Current.Rows) == 0 {
		welcome(c, m)
		return
	}
	TranscriptList(c, m)
}

// TranscriptList 渲染已投影的转录行并保持滚动跟随末尾；子agent 详情页复用同一条
// 渲染路径，因此工具卡、思考块、Markdown 与展开行为与主会话一致。
func TranscriptList(c *myui.Context, m components.Model) {
	m.Current.List.Key = func(i int) any { return m.Current.Rows[i].ID }
	m.Current.List.FollowEnd = true
	// 跟随用短时缓出曲线而不是弹簧：工具输出每 100ms 一批到达，弹簧在换目标时
	// 保留速度，连续增长会积累动量、在结束收起时过冲，看起来像弹跳；曲线每次从
	// 当前位置重新缓出，增量小、贴住内容，呈现为持续平滑的增长。
	follow := myui.Animation{Duration: 150 * time.Millisecond}
	m.Current.List.FollowAnimation = &follow
	myui.List(c, m.Current.List, len(m.Current.Rows), func(i int) {
		transcriptRow(c, m, m.Current.Rows[i])
	}).Grow(1).FillHeight().Padding(26, 24).Gap(30).Justify(myui.Start)
}

// welcome 是空白新会话的品牌欢迎页。
func welcome(c *myui.Context, m components.Model) {
	p := m.Palette
	myui.Column(c).Grow(1).FillWidth().Justify(myui.Center).AlignItems(myui.Center).
		Gap(14).Children(func() {
		components.BrandLockup(c, p, 44, "本地 AI 编程代理")
		myui.Text(c, "输入问题开始，或使用 @ 引用工作区文件").FontSize(11.5).
			TextColor(p.Muted()).Opacity(0.8)
	})
}

// transcriptRow 按行类型分发到对应消息组件。
func transcriptRow(c *myui.Context, m components.Model, row components.TranscriptRow) {
	switch row.Kind {
	case components.RowUser:
		userMessage(c, m, row.Block)
	case components.RowProcess:
		processGroup(c, m, row)
	case components.RowAssistant:
		assistantMessage(c, m, row.Block)
	case components.RowNotice:
		noticeMessage(c, row.Block, m.Palette)
	case components.RowError:
		errorMessage(c, row.Block, m.Palette)
	}
}
