package domain

import (
	"strconv"
	"strings"
)

// Restore 把快照历史消息还原为初始状态；流式状态为 idle。
// 助手消息里的工具调用参数会回填到对应工具结果卡片；没有结果的调用显示为已中止。
// 子agent 状态不来自快照，因此还原结果里没有它们（子agent 的历史同样走这里）。
func Restore(messages []Message) SessionState {
	s := SessionState{Stream: StreamIdle}
	calls := map[string]ToolCall{}
	results := map[string]bool{}
	for _, m := range messages {
		switch m.Role {
		case RoleAssistant:
			for _, call := range m.ToolCalls {
				calls[call.ID] = call
			}
		case RoleToolResult:
			results[m.ToolCallID] = true
		}
	}
	for _, m := range messages {
		switch m.Role {
		case RoleUser:
			s.appendBlock(Block{Kind: BlockUser, Text: m.Text, Images: m.Images})
		case RoleAssistant:
			if m.Thinking != "" {
				s.appendBlock(Block{Kind: BlockThinking, Text: m.Thinking})
			}
			if strings.TrimSpace(m.Text) != "" || len(m.Images) > 0 {
				s.appendBlock(Block{Kind: BlockAssistant, Text: m.Text, Images: m.Images})
			}
			for _, call := range m.ToolCalls {
				if results[call.ID] {
					continue
				}
				s.appendBlock(Block{
					Kind:       BlockTool,
					ToolName:   call.Name,
					ToolCallID: call.ID,
					ToolArgs:   call.Arguments,
					Tool:       ToolCancelled,
				})
			}
		case RoleToolResult:
			call := calls[m.ToolCallID]
			name := m.ToolName
			if name == "" {
				name = call.Name
			}
			status := ToolCompleted
			if m.IsError {
				status = ToolFailed
			}
			s.appendBlock(Block{
				Kind:       BlockTool,
				ToolName:   name,
				ToolCallID: m.ToolCallID,
				ToolArgs:   call.Arguments,
				ToolOutput: m.Text,
				ToolDiff:   m.ToolDiff,
				Tool:       status,
			})
		}
	}
	return s
}

// Reduce 消费一个规范化事件并返回新状态。
// 它没有 I/O 且结果确定，但会就地修改调用方拥有的 state（流式增量是热路径，不做整体复制）。
func Reduce(state SessionState, ev Event) SessionState {
	switch e := ev.(type) {
	case AgentStarted:
		state.Stream = StreamStreaming
	case AgentEnded:
		finishStreaming(&state)
		state.Retry = nil
		if e.WillRetry {
			state.Stream = StreamStreaming
		} else {
			state.Stream = StreamIdle
		}
	case TurnStarted:
	case TurnEnded:
		// 以回合结果兜底工具状态；实时流中 tool_execution_end 已先更新过同一张卡片。
		for _, m := range e.ToolResults {
			state.upsertToolResult(m)
		}
	case MessageStarted:
		reduceMessageStarted(&state, e.Message)
	case MessageUpdated:
		reduceMessageUpdated(&state, e)
	case MessageEnded:
		reduceMessageEnded(&state, e.Message)
	case ToolExecutionStarted:
		state.appendBlock(Block{
			Kind:       BlockTool,
			ToolName:   e.ToolName,
			ToolCallID: e.ToolCallID,
			ToolArgs:   e.Args,
			Tool:       ToolRunning,
		})
	case ToolExecutionUpdated:
		state.updateTool(e.ToolCallID, e.ToolName, e.Output, e.Diff, ToolRunning)
	case ToolExecutionEnded:
		status := ToolCompleted
		if e.IsError {
			status = ToolFailed
		}
		state.updateTool(e.ToolCallID, e.ToolName, e.Output, e.Diff, status)
	case QueueUpdated:
		state.Steering = len(e.Steering)
		state.FollowUp = len(e.FollowUp)
	case CompactionStarted:
		state.Compacting = true
		state.appendBlock(Block{Kind: BlockNotice, Text: "上下文压缩开始（" + reasonLabel(e.Reason) + "）"})
	case CompactionEnded:
		state.Compacting = false
		switch {
		case e.ErrorMessage != "":
			state.appendBlock(Block{Kind: BlockError, Text: "上下文压缩失败：" + e.ErrorMessage})
		case e.Aborted:
			state.appendBlock(Block{Kind: BlockNotice, Text: "上下文压缩已中止"})
		default:
			state.appendBlock(Block{Kind: BlockNotice, Text: "上下文压缩完成"})
		}
	case AutoRetryStarted:
		state.Retry = &RetryState{
			Attempt:      e.Attempt,
			MaxAttempts:  e.MaxAttempts,
			DelayMs:      e.DelayMs,
			ErrorMessage: e.ErrorMessage,
		}
		state.appendBlock(Block{Kind: BlockNotice, Text: retryLabel(e)})
	case AutoRetryEnded:
		state.Retry = nil
		if e.Success {
			state.appendBlock(Block{Kind: BlockNotice, Text: "自动重试成功（第 " + strconv.Itoa(e.Attempt) + " 次）"})
		} else {
			text := "自动重试失败"
			if e.FinalError != "" {
				text += "：" + e.FinalError
			}
			state.appendBlock(Block{Kind: BlockError, Text: text})
		}
	case SessionRenamed:
		state.Title = e.Name
	case ThinkingLevelChanged:
		state.ThinkingLevel = e.Level
	case ExtensionUIRequested:
		if e.Method == "notify" && e.Message != "" {
			state.Notifications = append(state.Notifications, ExtensionNotice{
				Text: e.Message,
				Type: e.NotifyType,
			})
			if len(state.Notifications) > 8 {
				state.Notifications = state.Notifications[len(state.Notifications)-8:]
			}
			break
		}
		if e.Method == "setStatus" && e.StatusKey != "" {
			status := state.ExtensionStatus
			if status == nil {
				status = map[string]string{}
			}
			if e.StatusText == nil || *e.StatusText == "" {
				delete(status, e.StatusKey)
			} else {
				status[e.StatusKey] = *e.StatusText
			}
			state.ExtensionStatus = status
			break
		}
		state.PendingUI = &UIRequest{
			ID:      e.ID,
			Method:  e.Method,
			Title:   e.Title,
			Message: e.Message,
			Options: e.Options,
		}
	case ExtensionFailed:
		text := "扩展出错"
		if e.ExtensionPath != "" {
			text += "（" + e.ExtensionPath + "）"
		}
		if e.Error != "" {
			text += "：" + e.Error
		}
		state.appendBlock(Block{Kind: BlockError, Text: text})
	case SubagentEvent:
		reduceSubagentEvent(&state, e)
	case SubagentsDiscovered:
		mergeSubagents(&state, e.Items)
	case SubagentHistoryLoaded:
		// 已经有了 live 块时不覆盖：历史文件是打开前的快照，可能落后于事件流。
		if i := state.subagentIndex(e.ID); i >= 0 && len(state.Subagents[i].State.Blocks) == 0 {
			state.Subagents[i].State = Restore(e.Messages)
		}
	case SubagentHistoryFailed:
		if i := state.subagentIndex(e.ID); i >= 0 {
			state.Subagents[i].Error = e.Error
		}
	case Interrupted:
		finishStreaming(&state)
		for i := range state.Blocks {
			if state.Blocks[i].Kind == BlockTool && state.Blocks[i].Tool == ToolRunning {
				state.Blocks[i].Tool = ToolCancelled
			}
		}
		state.Stream = StreamAborted
		state.Retry = nil
		state.Compacting = false
	case NoticeRaised:
		if e.Error {
			state.appendBlock(Block{Kind: BlockError, Text: e.Text})
		} else {
			state.appendBlock(Block{Kind: BlockNotice, Text: e.Text})
		}
	}
	return state
}

// appendBlock 分配块 ID 后追加。
func (s *SessionState) appendBlock(b Block) {
	s.nextID++
	b.ID = "b" + strconv.Itoa(s.nextID)
	s.Blocks = append(s.Blocks, b)
}

// insertBlock 分配块 ID 后在指定位置插入。
func (s *SessionState) insertBlock(at int, b Block) {
	s.nextID++
	b.ID = "b" + strconv.Itoa(s.nextID)
	s.Blocks = append(s.Blocks, Block{})
	copy(s.Blocks[at+1:], s.Blocks[at:])
	s.Blocks[at] = b
}

// lastStreaming 返回从末尾开始第一个指定类型且仍在流式输出的块下标，没有则返回 -1。
func (s *SessionState) lastStreaming(kind BlockKind) int {
	for i := len(s.Blocks) - 1; i >= 0; i-- {
		if s.Blocks[i].Kind == kind && s.Blocks[i].Streaming {
			return i
		}
	}
	return -1
}

// toolIndex 返回工具调用对应的卡片下标，没有则返回 -1。
func (s *SessionState) toolIndex(callID string) int {
	for i := len(s.Blocks) - 1; i >= 0; i-- {
		if s.Blocks[i].Kind == BlockTool && s.Blocks[i].ToolCallID == callID {
			return i
		}
	}
	return -1
}

// updateTool 更新工具卡片；缺少开始事件时补建卡片。
func (s *SessionState) updateTool(callID, name, output, diff string, status ToolState) {
	if i := s.toolIndex(callID); i >= 0 {
		b := &s.Blocks[i]
		if output != "" {
			b.ToolOutput = output
		}
		if diff != "" {
			b.ToolDiff = diff
		}
		b.Tool = status
		return
	}
	s.appendBlock(Block{
		Kind:       BlockTool,
		ToolName:   name,
		ToolCallID: callID,
		ToolOutput: output,
		ToolDiff:   diff,
		Tool:       status,
	})
}

// upsertToolResult 把 toolResult 消息落到工具卡片；实时流中卡片通常已由执行事件创建。
func (s *SessionState) upsertToolResult(m Message) {
	if i := s.toolIndex(m.ToolCallID); i >= 0 {
		b := &s.Blocks[i]
		if m.Text != "" {
			b.ToolOutput = m.Text
		}
		if m.ToolDiff != "" {
			b.ToolDiff = m.ToolDiff
		}
		if m.IsError {
			b.Tool = ToolFailed
		} else {
			b.Tool = ToolCompleted
		}
		return
	}
	status := ToolCompleted
	if m.IsError {
		status = ToolFailed
	}
	s.appendBlock(Block{
		Kind:       BlockTool,
		ToolName:   m.ToolName,
		ToolCallID: m.ToolCallID,
		ToolOutput: m.Text,
		ToolDiff:   m.ToolDiff,
		Tool:       status,
	})
}

// reduceMessageStarted 处理 message_start。
func reduceMessageStarted(s *SessionState, m Message) {
	switch m.Role {
	case RoleUser:
		s.appendBlock(Block{Kind: BlockUser, Text: m.Text, Images: m.Images})
	case RoleAssistant:
		if m.Thinking != "" {
			s.appendBlock(Block{Kind: BlockThinking, Text: m.Thinking, Streaming: true})
		}
		// 纯工具调用的助手消息没有正文：不建空块。空块会多占一个行距，
		// message_end 删除它时与工具卡片插入同帧发生，列表高度会来回跳。
		if m.Text != "" || len(m.Images) > 0 {
			s.appendBlock(Block{Kind: BlockAssistant, Text: m.Text, Images: m.Images, Streaming: true})
		}
	case RoleToolResult:
		s.upsertToolResult(m)
	}
}

// reduceMessageUpdated 处理 message_update；partial 消息携带完整内容，因此以它为准覆盖块文本。
func reduceMessageUpdated(s *SessionState, e MessageUpdated) {
	m := e.Message
	if m.Role == RoleToolResult {
		s.upsertToolResult(m)
		return
	}
	if m.Role != RoleAssistant {
		return
	}
	if m.Thinking != "" {
		if i := s.lastStreaming(BlockThinking); i >= 0 {
			s.Blocks[i].Text = m.Thinking
		} else {
			b := Block{Kind: BlockThinking, Text: m.Thinking, Streaming: true}
			if i := s.lastStreaming(BlockAssistant); i >= 0 {
				s.insertBlock(i, b)
			} else {
				s.appendBlock(b)
			}
		}
	}
	if i := s.lastStreaming(BlockAssistant); i >= 0 {
		s.Blocks[i].Text = m.Text
		if len(m.Images) > 0 {
			s.Blocks[i].Images = m.Images
		}
	} else if m.Text != "" || len(m.Images) > 0 {
		s.appendBlock(Block{Kind: BlockAssistant, Text: m.Text, Images: m.Images, Streaming: true})
	}
	if e.Update.Kind == UpdateError {
		finishStreaming(s)
		if e.Update.Reason == "aborted" {
			s.Stream = StreamAborted
		} else {
			s.Stream = StreamError
		}
		if m.ErrorMessage != "" && !s.hasError(m.ErrorMessage) {
			s.appendBlock(Block{Kind: BlockError, Text: m.ErrorMessage})
		}
	}
}

// reduceMessageEnded 处理 message_end。
func reduceMessageEnded(s *SessionState, m Message) {
	switch m.Role {
	case RoleAssistant:
		if i := s.lastStreaming(BlockAssistant); i >= 0 {
			s.Blocks[i].Text = m.Text
			if len(m.Images) > 0 {
				s.Blocks[i].Images = m.Images
			}
			s.Blocks[i].Streaming = false
			if strings.TrimSpace(m.Text) == "" && len(s.Blocks[i].Images) == 0 {
				s.Blocks = append(s.Blocks[:i], s.Blocks[i+1:]...)
			}
		} else if (strings.TrimSpace(m.Text) != "" || len(m.Images) > 0) &&
			!s.hasAssistantText(m.Text) {
			s.appendBlock(Block{Kind: BlockAssistant, Text: m.Text, Images: m.Images})
		}
		if i := s.lastStreaming(BlockThinking); i >= 0 {
			s.Blocks[i].Streaming = false
		}
		switch m.StopReason {
		case "aborted":
			s.Stream = StreamAborted
		case "error":
			s.Stream = StreamError
		}
		if m.ErrorMessage != "" && !s.hasError(m.ErrorMessage) {
			s.appendBlock(Block{Kind: BlockError, Text: m.ErrorMessage})
		}
	case RoleToolResult:
		s.upsertToolResult(m)
	}
}

// finishStreaming 清除所有流式标记。
func finishStreaming(s *SessionState) {
	for i := range s.Blocks {
		s.Blocks[i].Streaming = false
	}
}

// hasError 用于避免 message_end 与 error 增量重复追加同一条错误。
func (s *SessionState) hasError(text string) bool {
	for i := len(s.Blocks) - 1; i >= 0; i-- {
		if s.Blocks[i].Kind == BlockError && s.Blocks[i].Text == text {
			return true
		}
	}
	return false
}

// hasAssistantText 报告最后一条助手块是否已是这段文本，避免 message_end 重复追加。
func (s *SessionState) hasAssistantText(text string) bool {
	for i := len(s.Blocks) - 1; i >= 0; i-- {
		if s.Blocks[i].Kind == BlockAssistant {
			return s.Blocks[i].Text == text
		}
	}
	return false
}

// subagentIndex 返回子agent 在列表中的下标；没有时返回 -1。
func (s *SessionState) subagentIndex(id string) int {
	for i := range s.Subagents {
		if s.Subagents[i].ID == id {
			return i
		}
	}
	return -1
}

// upsertSubagent 返回 id 对应的下标，首次出现时追加一项。
func (s *SessionState) upsertSubagent(id string) int {
	if i := s.subagentIndex(id); i >= 0 {
		return i
	}
	s.Subagents = append(s.Subagents, SubagentState{ID: id, State: SessionState{Stream: StreamIdle}})
	return len(s.Subagents) - 1
}

// reduceSubagentEvent 按 ID 归约子agent：更新元数据，内部事件进入该子agent 自己的状态。
// 并行时多个 ID 各自独立，互不影响。
func reduceSubagentEvent(s *SessionState, e SubagentEvent) {
	if e.ID == "" {
		return
	}
	sub := &s.Subagents[s.upsertSubagent(e.ID)]
	// 元数据只在事件携带时更新：后续的内部事件不带描述，不能把已有的清空。
	if e.Description != "" {
		sub.Description = e.Description
	}
	if e.SessionPath != "" {
		sub.SessionPath = e.SessionPath
	}
	if e.Status != "" {
		sub.Status = e.Status
	}
	if e.Error != "" {
		sub.Error = e.Error
	}
	// 模型同样只在事件携带时更新：结束事件与内部事件通常不带 model。
	if e.Model != nil {
		if e.Model.Provider != "" {
			sub.ModelProvider = e.Model.Provider
		}
		if e.Model.ID != "" {
			sub.ModelID = e.Model.ID
		}
		if e.Model.Name != "" {
			sub.ModelName = e.Model.Name
		}
	}
	if e.Event != nil {
		sub.State = Reduce(sub.State, e.Event)
	}
}

// mergeSubagents 合并历史子agent 元数据：只追加缺失的 ID，已有条目保持 live 状态。
func mergeSubagents(s *SessionState, items []SubagentInfo) {
	for _, item := range items {
		if item.ID == "" || s.subagentIndex(item.ID) >= 0 {
			continue
		}
		status := item.Status
		if status == "" {
			status = SubagentCompleted
		}
		s.Subagents = append(s.Subagents, SubagentState{
			ID:            item.ID,
			Description:   item.Name,
			Status:        status,
			SessionPath:   item.SessionPath,
			ModelProvider: item.ModelProvider,
			ModelID:       item.ModelID,
			ModelName:     item.ModelName,
			State:         SessionState{Stream: StreamIdle},
		})
	}
}

// reasonLabel 把压缩原因枚举翻译成中文说明。
func reasonLabel(reason string) string {
	switch reason {
	case "manual":
		return "手动"
	case "threshold":
		return "达到阈值"
	case "overflow":
		return "上下文溢出"
	default:
		return reason
	}
}

// retryLabel 生成自动重试提示。
func retryLabel(e AutoRetryStarted) string {
	text := "自动重试 " + strconv.Itoa(e.Attempt) + "/" + strconv.Itoa(e.MaxAttempts)
	if e.DelayMs > 0 {
		text += "，" + strconv.Itoa(e.DelayMs) + "ms 后"
	}
	if e.ErrorMessage != "" {
		text += "：" + e.ErrorMessage
	}
	return text
}
