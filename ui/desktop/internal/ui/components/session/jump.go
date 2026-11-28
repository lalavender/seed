package sessionui

import (
	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
)

// JumpState 是下一帧要执行的跳转；由 ui.app 在视图构建阶段消费。
type JumpState struct {
	Block string
	Turn  int
	Top   bool
	End   bool
}

// ToBlock 请求下一帧滚到指定块。
func ToBlock(j *JumpState, id string) {
	if id == "" {
		return
	}
	j.Block = id
}

// ToLatest 请求下一帧滚到会话末尾。
func ToLatest(j *JumpState) { j.End = true }

// ToTop 请求下一帧滚到会话顶部。
func ToTop(j *JumpState) { j.Top = true }

// ToTurn 请求跳到上一条或下一条用户消息。
func ToTurn(j *JumpState, delta int) {
	if delta == 0 {
		return
	}
	j.Turn = delta
}

// Handle 在视图构建阶段消费跳转请求；列表的滚动请求必须从视图发出。
func Handle(j *JumpState, state *domain.SessionState, list *myui.ListState, expanded map[string]bool) {
	if j.Block != "" {
		id := j.Block
		j.Block = ""
		if index := BlockIndex(state.Blocks, id); index >= 0 {
			switch state.Blocks[index].Kind {
			case domain.BlockThinking, domain.BlockTool:
				expanded[id] = true
			}
			list.ScrollTo(index, myui.Start)
		}
	}
	if j.Turn != 0 {
		first, _ := list.Visible()
		if index := turnTarget(state.Blocks, first, j.Turn); index >= 0 {
			list.ScrollTo(index, myui.Start)
		}
		j.Turn = 0
	}
	if j.Top {
		list.ScrollTo(0, myui.Start)
		j.Top = false
	}
	if j.End {
		list.ScrollToEnd()
		j.End = false
	}
}

// BlockIndex 返回块 ID 在转录中的行号；不存在时返回 -1。
func BlockIndex(blocks []domain.Block, id string) int {
	for i := range blocks {
		if blocks[i].ID == id {
			return i
		}
	}
	return -1
}

// turnTarget 从当前可见首行出发找上一条或下一条用户消息。
func turnTarget(blocks []domain.Block, first, delta int) int {
	if len(blocks) == 0 || delta == 0 {
		return -1
	}
	if delta > 0 {
		for i := max(first+1, 0); i < len(blocks); i++ {
			if blocks[i].Kind == domain.BlockUser {
				return i
			}
		}
		return -1
	}
	start := first - 1
	if first < 0 {
		start = len(blocks) - 1
	}
	for i := start; i >= 0; i-- {
		if blocks[i].Kind == domain.BlockUser {
			return i
		}
	}
	return -1
}
