package domain

import (
	"reflect"
	"testing"
)

// strPtr 返回字符串指针，用于可空状态文本。
func strPtr(value string) *string { return &value }

// assistantMessage 构造一条助手消息；partial 用空 StopReason 表示流式中的部分消息。
func assistantMessage(text, thinking string) Message {
	return Message{
		Role:       RoleAssistant,
		Text:       text,
		Thinking:   thinking,
		StopReason: "stop",
	}
}

// kinds 返回所有块的类型序列，便于断言顺序。
func kinds(s SessionState) []BlockKind {
	out := make([]BlockKind, len(s.Blocks))
	for i, b := range s.Blocks {
		out[i] = b.Kind
	}
	return out
}

func TestReduce(t *testing.T) {
	tests := []struct {
		name   string
		start  SessionState
		events []Event
		want   func(t *testing.T, s SessionState)
	}{
		{
			name: "text stream produces user and assistant blocks",
			events: []Event{
				AgentStarted{},
				TurnStarted{},
				MessageStarted{Message: Message{Role: RoleUser, Text: "用一句话解释差分渲染"}},
				MessageEnded{Message: Message{Role: RoleUser, Text: "用一句话解释差分渲染"}},
				MessageStarted{Message: assistantMessage("", "")},
				MessageUpdated{Message: assistantMessage("", ""), Update: AssistantUpdate{Kind: UpdateTextStart}},
				MessageUpdated{Message: assistantMessage("差分渲染只重写", ""), Update: AssistantUpdate{Kind: UpdateTextDelta, Delta: "差分渲染只重写"}},
				MessageUpdated{Message: assistantMessage("差分渲染只重写变化的行。", ""), Update: AssistantUpdate{Kind: UpdateTextDelta, Delta: "变化的行。"}},
				MessageUpdated{Message: assistantMessage("差分渲染只重写变化的行。", ""), Update: AssistantUpdate{Kind: UpdateTextEnd, Content: "差分渲染只重写变化的行。"}},
				MessageEnded{Message: assistantMessage("差分渲染只重写变化的行。", "")},
				TurnEnded{Message: assistantMessage("差分渲染只重写变化的行。", "")},
				AgentEnded{},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if got := kinds(s); !reflect.DeepEqual(got, []BlockKind{BlockUser, BlockAssistant}) {
					t.Fatalf("块类型 = %v，期望 [user assistant]", got)
				}
				if s.Blocks[0].Text != "用一句话解释差分渲染" {
					t.Fatalf("用户块文本 = %q", s.Blocks[0].Text)
				}
				if s.Blocks[1].Text != "差分渲染只重写变化的行。" {
					t.Fatalf("助手块文本 = %q", s.Blocks[1].Text)
				}
				if s.Blocks[1].Streaming {
					t.Fatal("助手块仍在流式")
				}
				if s.Stream != StreamIdle {
					t.Fatalf("流状态 = %q，期望 idle", s.Stream)
				}
			},
		},
		{
			name: "thinking block precedes assistant text",
			events: []Event{
				AgentStarted{},
				MessageStarted{Message: assistantMessage("", "先看调用点")},
				MessageUpdated{Message: assistantMessage("", "先看调用点，再看缓存。"), Update: AssistantUpdate{Kind: UpdateThinkingDelta, Delta: "，再看缓存。"}},
				MessageUpdated{Message: assistantMessage("答案。", "先看调用点，再看缓存。"), Update: AssistantUpdate{Kind: UpdateTextDelta, Delta: "答案。"}},
				MessageEnded{Message: assistantMessage("答案。", "先看调用点，再看缓存。")},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if got := kinds(s); !reflect.DeepEqual(got, []BlockKind{BlockThinking, BlockAssistant}) {
					t.Fatalf("块类型 = %v，期望 [thinking assistant]", got)
				}
				if s.Blocks[0].Text != "先看调用点，再看缓存。" {
					t.Fatalf("思考块文本 = %q", s.Blocks[0].Text)
				}
				if s.Blocks[1].Text != "答案。" {
					t.Fatalf("助手块文本 = %q", s.Blocks[1].Text)
				}
			},
		},
		{
			name: "tool call turn replaces empty assistant block with tool card",
			events: []Event{
				AgentStarted{},
				MessageStarted{Message: assistantMessage("", "")},
				MessageUpdated{Message: assistantMessage("", ""), Update: AssistantUpdate{Kind: UpdateToolCallStart, ContentIndex: 0}},
				MessageUpdated{Message: Message{Role: RoleAssistant, ToolCalls: []ToolCall{{ID: "call_1", Name: "bash", Arguments: "go test ./..."}}}, Update: AssistantUpdate{Kind: UpdateToolCallEnd, ToolCall: &ToolCall{ID: "call_1", Name: "bash", Arguments: "go test ./..."}}},
				MessageEnded{Message: Message{Role: RoleAssistant, StopReason: "toolUse"}},
				ToolExecutionStarted{ToolCallID: "call_1", ToolName: "bash", Args: "go test ./..."},
				ToolExecutionUpdated{ToolCallID: "call_1", ToolName: "bash", Output: "ok  seed/ui/tui  0.84s"},
				ToolExecutionEnded{ToolCallID: "call_1", ToolName: "bash", Output: "ok  seed/ui/tui  0.84s"},
				MessageStarted{Message: Message{Role: RoleToolResult, ToolCallID: "call_1", ToolName: "bash", Text: "ok  seed/ui/tui  0.84s"}},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if got := kinds(s); !reflect.DeepEqual(got, []BlockKind{BlockTool}) {
					t.Fatalf("块类型 = %v，期望 [tool]", got)
				}
				b := s.Blocks[0]
				if b.Tool != ToolCompleted {
					t.Fatalf("工具状态 = %q，期望 completed", b.Tool)
				}
				if b.ToolName != "bash" || b.ToolArgs != "go test ./..." {
					t.Fatalf("工具卡片 = %+v", b)
				}
				if b.ToolOutput != "ok  seed/ui/tui  0.84s" {
					t.Fatalf("工具输出 = %q", b.ToolOutput)
				}
			},
		},
		{
			name: "failed tool execution",
			events: []Event{
				AgentStarted{},
				ToolExecutionStarted{ToolCallID: "call_1", ToolName: "bash", Args: "false"},
				ToolExecutionEnded{ToolCallID: "call_1", ToolName: "bash", Output: "exit status 1", IsError: true},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if s.Blocks[0].Tool != ToolFailed {
					t.Fatalf("工具状态 = %q，期望 failed", s.Blocks[0].Tool)
				}
			},
		},
		{
			name: "interrupted cancels streaming assistant and running tools",
			events: []Event{
				AgentStarted{},
				MessageStarted{Message: assistantMessage("写到一半", "")},
				ToolExecutionStarted{ToolCallID: "call_1", ToolName: "bash"},
				Interrupted{},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if s.Stream != StreamAborted {
					t.Fatalf("流状态 = %q，期望 aborted", s.Stream)
				}
				if s.Blocks[1].Streaming {
					t.Fatal("助手块仍在流式")
				}
				if s.Blocks[1].Tool != ToolCancelled {
					t.Fatalf("工具状态 = %q，期望 cancelled", s.Blocks[1].Tool)
				}
			},
		},
		{
			name: "queue update keeps counts",
			events: []Event{
				QueueUpdated{
					Steering: []string{"先停一下"},
					FollowUp: []string{"然后继续", "再总结"},
				},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if s.Steering != 1 || s.FollowUp != 2 {
					t.Fatalf("队列计数 = %d/%d，期望 1/2", s.Steering, s.FollowUp)
				}
			},
		},
		{
			name: "compaction start and aborted end produce notices",
			events: []Event{
				CompactionStarted{Reason: "threshold"},
				CompactionEnded{Reason: "threshold", Aborted: true},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if got := kinds(s); !reflect.DeepEqual(got, []BlockKind{BlockNotice, BlockNotice}) {
					t.Fatalf("块类型 = %v，期望两个 notice", got)
				}
				if s.Compacting {
					t.Fatal("压缩标记未清除")
				}
				if s.Blocks[1].Text != "上下文压缩已中止" {
					t.Fatalf("结束提示 = %q", s.Blocks[1].Text)
				}
			},
		},
		{
			name: "auto retry failure ends with error block",
			events: []Event{
				AutoRetryStarted{Attempt: 1, MaxAttempts: 3, DelayMs: 2000, ErrorMessage: "overloaded"},
				AutoRetryEnded{Success: false, Attempt: 1, FinalError: "overloaded"},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if got := kinds(s); !reflect.DeepEqual(got, []BlockKind{BlockNotice, BlockError}) {
					t.Fatalf("块类型 = %v，期望 [notice error]", got)
				}
				if s.Retry != nil {
					t.Fatal("重试状态未清除")
				}
			},
		},
		{
			name: "session info and thinking level",
			events: []Event{
				SessionRenamed{Name: "RPC 模式重构"},
				ThinkingLevelChanged{Level: "high"},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if s.Title != "RPC 模式重构" || s.ThinkingLevel != "high" {
					t.Fatalf("标题/档位 = %q/%q", s.Title, s.ThinkingLevel)
				}
			},
		},
		{
			name: "extension ui request is kept and extension error is shown",
			events: []Event{
				ExtensionUIRequested{ID: "ui1", Method: "select", Title: "选择执行范围", Options: []string{"仅本次", "本会话"}},
				ExtensionFailed{ExtensionPath: "/tmp/ext.js", Error: "boom"},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if s.PendingUI == nil || s.PendingUI.ID != "ui1" || len(s.PendingUI.Options) != 2 {
					t.Fatalf("待处理 UI 请求 = %+v", s.PendingUI)
				}
				if got := kinds(s); !reflect.DeepEqual(got, []BlockKind{BlockError}) {
					t.Fatalf("块类型 = %v，期望 [error]", got)
				}
			},
		},
		{
			name: "extension status is stored and cleared",
			events: []Event{
				ExtensionUIRequested{Method: "setStatus", StatusKey: "goal", StatusText: strPtr("Goal paused: need key")},
				ExtensionUIRequested{Method: "setStatus", StatusKey: "other", StatusText: strPtr("x")},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if s.ExtensionStatus["goal"] != "Goal paused: need key" || s.ExtensionStatus["other"] != "x" {
					t.Fatalf("状态映射 = %v", s.ExtensionStatus)
				}
				if s.PendingUI != nil {
					t.Fatalf("setStatus 不应记待处理请求：%+v", s.PendingUI)
				}
			},
		},
		{
			name: "extension status clears with null text",
			events: []Event{
				ExtensionUIRequested{Method: "setStatus", StatusKey: "goal", StatusText: strPtr("Goal: x")},
				ExtensionUIRequested{Method: "setStatus", StatusKey: "goal", StatusText: nil},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if _, ok := s.ExtensionStatus["goal"]; ok {
					t.Fatalf("状态应被清除：%v", s.ExtensionStatus)
				}
			},
		},
		{
			name: "extension notify queues desktop notifications",
			events: []Event{
				ExtensionUIRequested{Method: "notify", Message: "目标已阻塞", NotifyType: "warning"},
				ExtensionUIRequested{Method: "notify", Message: "已恢复目标", NotifyType: "info"},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if len(s.Notifications) != 2 || s.Notifications[0].Text != "目标已阻塞" ||
					s.Notifications[0].Type != "warning" {
					t.Fatalf("通知队列 = %+v", s.Notifications)
				}
				if s.PendingUI != nil {
					t.Fatalf("notify 不应记待处理请求：%+v", s.PendingUI)
				}
			},
		},
		{
			name: "extension notify queue is capped",
			events: []Event{
				ExtensionUIRequested{Method: "notify", Message: "1"},
				ExtensionUIRequested{Method: "notify", Message: "2"},
				ExtensionUIRequested{Method: "notify", Message: "3"},
				ExtensionUIRequested{Method: "notify", Message: "4"},
				ExtensionUIRequested{Method: "notify", Message: "5"},
				ExtensionUIRequested{Method: "notify", Message: "6"},
				ExtensionUIRequested{Method: "notify", Message: "7"},
				ExtensionUIRequested{Method: "notify", Message: "8"},
				ExtensionUIRequested{Method: "notify", Message: "9"},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if len(s.Notifications) != 8 || s.Notifications[0].Text != "2" || s.Notifications[7].Text != "9" {
					t.Fatalf("通知上限不符：%+v", s.Notifications)
				}
			},
		},
		{
			name: "notice raised marks errors",
			events: []Event{
				NoticeRaised{Text: "就绪"},
				NoticeRaised{Text: "客户端未就绪", Error: true},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if got := kinds(s); !reflect.DeepEqual(got, []BlockKind{BlockNotice, BlockError}) {
					t.Fatalf("块类型 = %v，期望 [notice error]", got)
				}
			},
		},
		{
			name: "assistant error update sets error stream",
			events: []Event{
				AgentStarted{},
				MessageStarted{Message: assistantMessage("", "")},
				MessageUpdated{
					Message: Message{Role: RoleAssistant, ErrorMessage: "连接中断"},
					Update:  AssistantUpdate{Kind: UpdateError, Reason: "error"},
				},
			},
			want: func(t *testing.T, s SessionState) {
				t.Helper()
				if s.Stream != StreamError {
					t.Fatalf("流状态 = %q，期望 error", s.Stream)
				}
				// 空文本的助手消息不建块，错误块直接排在第一位。
				if len(s.Blocks) != 1 || s.Blocks[0].Kind != BlockError || s.Blocks[0].Text != "连接中断" {
					t.Fatalf("错误块 = %+v", s.Blocks)
				}
			},
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			state := tt.start
			for _, ev := range tt.events {
				state = Reduce(state, ev)
			}
			tt.want(t, state)
		})
	}
}

func TestRestore(t *testing.T) {
	s := Restore([]Message{
		{Role: RoleUser, Text: "问题"},
		{Role: RoleAssistant, Text: "回答", Thinking: "想一想"},
		{Role: RoleToolResult, ToolCallID: "call_1", ToolName: "bash", Text: "ok"},
		{Role: RoleAssistant, Text: "结论"},
	})
	if got := kinds(s); !reflect.DeepEqual(got, []BlockKind{BlockUser, BlockThinking, BlockAssistant, BlockTool, BlockAssistant}) {
		t.Fatalf("块类型 = %v", got)
	}
	if s.Blocks[3].Tool != ToolCompleted {
		t.Fatalf("还原的工具状态 = %q，期望 completed", s.Blocks[3].Tool)
	}
	if s.Stream != StreamIdle {
		t.Fatalf("还原的流状态 = %q，期望 idle", s.Stream)
	}
}

func TestReduceToolDiff(t *testing.T) {
	s := Reduce(SessionState{}, ToolExecutionStarted{ToolCallID: "call_1", ToolName: "edit", Args: "path: a.go"})
	s = Reduce(s, ToolExecutionEnded{
		ToolCallID: "call_1",
		ToolName:   "edit",
		Output:     "Successfully replaced 1 block(s) in a.go.",
		Diff:       "-1 old\n+1 new",
	})
	if len(s.Blocks) != 1 || s.Blocks[0].ToolDiff != "-1 old\n+1 new" {
		t.Fatalf("实时 diff 未落到卡片：%+v", s.Blocks)
	}

	restored := Restore([]Message{{
		Role:       RoleToolResult,
		ToolCallID: "call_1",
		ToolName:   "edit",
		Text:       "完成",
		ToolDiff:   "-2 a\n+2 b",
	}})
	if len(restored.Blocks) != 1 || restored.Blocks[0].ToolDiff != "-2 a\n+2 b" {
		t.Fatalf("还原 diff 未落到卡片：%+v", restored.Blocks)
	}
}

// TestReduceSubagentEvent 覆盖子agent 事件：元数据只增不减，内部事件进入子会话自己的状态。
func TestReduceSubagentEvent(t *testing.T) {
	var s SessionState
	s = Reduce(s, SubagentEvent{
		ID:          "sub-1",
		Description: "inspect the auth flow",
		Status:      SubagentRunning,
		SessionPath: "/tmp/parent.jsonl/sub-1.jsonl",
	})
	if len(s.Subagents) != 1 || s.Subagents[0].Description != "inspect the auth flow" ||
		s.Subagents[0].SessionPath != "/tmp/parent.jsonl/sub-1.jsonl" {
		t.Fatalf("首个事件未建立子agent：%+v", s.Subagents)
	}
	// 内部事件沿用主会话的归约：消息与工具都落到子会话自己的块里。
	s = Reduce(s, SubagentEvent{ID: "sub-1", Status: SubagentRunning, Event: MessageStarted{
		Message: Message{Role: RoleAssistant, Text: "先看登录入口"},
	}})
	s = Reduce(s, SubagentEvent{ID: "sub-1", Status: SubagentRunning, Event: ToolExecutionStarted{
		ToolCallID: "call-1", ToolName: "read", Args: "path: a.py",
	}})
	s = Reduce(s, SubagentEvent{ID: "sub-1", Status: SubagentRunning, Event: ToolExecutionEnded{
		ToolCallID: "call-1", ToolName: "read", Output: "file contents",
	}})
	sub := s.Subagents[0]
	if got := kinds(sub.State); !reflect.DeepEqual(got, []BlockKind{BlockAssistant, BlockTool}) {
		t.Fatalf("子会话块类型 = %v，期望 [assistant tool]", got)
	}
	if sub.State.Blocks[1].ToolOutput != "file contents" || sub.State.Blocks[1].Tool != ToolCompleted {
		t.Fatalf("子会话工具卡 = %+v", sub.State.Blocks[1])
	}
	// customEvent 是广播事件，不应留下永不清理的待响应请求。
	if s.PendingUI != nil {
		t.Fatalf("子agent 事件不应记待处理 UI 请求：%+v", s.PendingUI)
	}
	// 描述只在事件携带非空值时更新。
	s = Reduce(s, SubagentEvent{ID: "sub-1", Status: SubagentRunning})
	if s.Subagents[0].Description != "inspect the auth flow" {
		t.Fatalf("空描述覆盖了已有描述：%q", s.Subagents[0].Description)
	}
	s = Reduce(s, SubagentEvent{ID: "sub-1", Status: SubagentFailed, Error: "子agent执行失败：boom"})
	if s.Subagents[0].Status != SubagentFailed || s.Subagents[0].Error != "子agent执行失败：boom" {
		t.Fatalf("失败状态未更新：%+v", s.Subagents[0])
	}
}

// TestReduceSubagentModel 覆盖子agent 模型的合并：开始事件写入，后续事件不携带时保持，
// 只带 provider/id 的更新不清空已有名字。
func TestReduceSubagentModel(t *testing.T) {
	var s SessionState
	s = Reduce(s, SubagentEvent{
		ID:     "sub-1",
		Status: SubagentRunning,
		Model:  &SubagentModel{Provider: "anthropic", ID: "claude-x", Name: "Claude X"},
	})
	sub := s.Subagents[0]
	if sub.ModelProvider != "anthropic" || sub.ModelID != "claude-x" || sub.ModelName != "Claude X" {
		t.Fatalf("开始事件的模型未保存：%+v", sub)
	}
	s = Reduce(s, SubagentEvent{ID: "sub-1", Status: SubagentRunning, Event: MessageStarted{
		Message: Message{Role: RoleAssistant, Text: "先看登录入口"},
	}})
	if s.Subagents[0].ModelID != "claude-x" || s.Subagents[0].ModelName != "Claude X" {
		t.Fatalf("没有 model 的事件不应清空模型：%+v", s.Subagents[0])
	}
	s = Reduce(s, SubagentEvent{ID: "sub-1", Status: SubagentRunning,
		Model: &SubagentModel{Provider: "openai", ID: "gpt-x"}})
	if s.Subagents[0].ModelProvider != "openai" || s.Subagents[0].ModelID != "gpt-x" ||
		s.Subagents[0].ModelName != "Claude X" {
		t.Fatalf("部分模型更新不符：%+v", s.Subagents[0])
	}
}

// TestReduceSubagentParallel 覆盖并行：多个 ID 各自累积，互不覆盖。
func TestReduceSubagentParallel(t *testing.T) {
	var s SessionState
	s = Reduce(s, SubagentEvent{ID: "sub-1", Description: "读配置", Status: SubagentRunning})
	s = Reduce(s, SubagentEvent{ID: "sub-2", Description: "跑测试", Status: SubagentRunning})
	s = Reduce(s, SubagentEvent{ID: "sub-1", Status: SubagentRunning,
		Event: MessageEnded{Message: Message{Role: RoleAssistant, Text: "配置在 a.py"}}})
	s = Reduce(s, SubagentEvent{ID: "sub-2", Status: SubagentRunning,
		Event: ToolExecutionStarted{ToolCallID: "call-2", ToolName: "bash", Args: "go test ./..."}})
	if len(s.Subagents) != 2 {
		t.Fatalf("子agent 数 = %d，期望 2", len(s.Subagents))
	}
	if s.Subagents[0].ID != "sub-1" || s.Subagents[0].Description != "读配置" {
		t.Fatalf("第一个子agent = %+v", s.Subagents[0])
	}
	if s.Subagents[1].ID != "sub-2" || s.Subagents[1].Description != "跑测试" {
		t.Fatalf("第二个子agent = %+v", s.Subagents[1])
	}
	if got := kinds(s.Subagents[0].State); !reflect.DeepEqual(got, []BlockKind{BlockAssistant}) {
		t.Fatalf("第一个子会话块类型 = %v，期望 [assistant]", got)
	}
	if got := kinds(s.Subagents[1].State); !reflect.DeepEqual(got, []BlockKind{BlockTool}) {
		t.Fatalf("第二个子会话块类型 = %v，期望 [tool]", got)
	}
	if s.Subagents[0].State.Blocks[0].Text != "配置在 a.py" {
		t.Fatalf("第一个子会话正文 = %q", s.Subagents[0].State.Blocks[0].Text)
	}
}

// TestReduceSubagentsDiscovered 覆盖历史列表：只补缺失 ID，不覆盖 live 状态。
func TestReduceSubagentsDiscovered(t *testing.T) {
	var s SessionState
	s = Reduce(s, SubagentEvent{ID: "sub-live", Description: "新任务", Status: SubagentRunning,
		Event: MessageEnded{Message: Message{Role: RoleAssistant, Text: "live 输出"}}})
	s = Reduce(s, SubagentsDiscovered{Items: []SubagentInfo{
		{ID: "sub-live", Name: "旧描述", Status: SubagentCompleted, SessionPath: "/tmp/old.jsonl",
			ModelProvider: "openai", ModelID: "gpt-old"},
		{ID: "sub-history", Name: "历史任务", Status: SubagentCompleted, SessionPath: "/tmp/h.jsonl",
			ModelProvider: "anthropic", ModelID: "claude-x"},
		{ID: "", Name: "空 ID 应忽略", Status: SubagentCompleted},
	}})
	if len(s.Subagents) != 2 {
		t.Fatalf("子agent 数 = %d，期望 2（空 ID 忽略）", len(s.Subagents))
	}
	live := s.Subagents[0]
	if live.Description != "新任务" || live.Status != SubagentRunning || live.SessionPath != "" {
		t.Fatalf("历史元数据覆盖了 live 状态：%+v", live)
	}
	if live.ModelID != "" || live.ModelProvider != "" {
		t.Fatalf("历史模型覆盖了 live 模型：%+v", live)
	}
	history := s.Subagents[1]
	if history.ID != "sub-history" || history.Description != "历史任务" ||
		history.Status != SubagentCompleted || history.SessionPath != "/tmp/h.jsonl" {
		t.Fatalf("历史子agent 未合并：%+v", history)
	}
	if history.ModelProvider != "anthropic" || history.ModelID != "claude-x" {
		t.Fatalf("历史模型未合并：%+v", history)
	}
	if len(history.State.Blocks) != 0 || history.State.Stream != StreamIdle {
		t.Fatalf("历史子agent 的空状态不符：%+v", history.State)
	}
	// 缺少 status 的历史项按已完成处理。
	s = Reduce(s, SubagentsDiscovered{Items: []SubagentInfo{{ID: "sub-nostatus", Name: "无状态"}}})
	if got := s.Subagents[2].Status; got != SubagentCompleted {
		t.Fatalf("缺失状态 = %q，期望 completed", got)
	}
}

// TestReduceSubagentHistory 覆盖历史消息还原与加载失败。
func TestReduceSubagentHistory(t *testing.T) {
	var s SessionState
	s = Reduce(s, SubagentsDiscovered{Items: []SubagentInfo{
		{ID: "sub-1", Name: "历史任务", Status: SubagentCompleted, SessionPath: "/tmp/s1.jsonl"},
	}})
	s = Reduce(s, SubagentHistoryLoaded{ID: "sub-1", Messages: []Message{
		{Role: RoleUser, Text: "看看配置"},
		{Role: RoleAssistant, Text: "配置在 a.py"},
	}})
	if got := kinds(s.Subagents[0].State); !reflect.DeepEqual(got, []BlockKind{BlockUser, BlockAssistant}) {
		t.Fatalf("历史转录块类型 = %v，期望 [user assistant]", got)
	}
	if s.Subagents[0].State.Blocks[1].Text != "配置在 a.py" {
		t.Fatalf("历史转录正文 = %q", s.Subagents[0].State.Blocks[1].Text)
	}
	// 未知 ID 的还原与失败都忽略，不新建条目。
	s = Reduce(s, SubagentHistoryLoaded{ID: "missing", Messages: []Message{{Role: RoleUser, Text: "x"}}})
	s = Reduce(s, SubagentHistoryFailed{ID: "missing", Error: "boom"})
	if len(s.Subagents) != 1 {
		t.Fatalf("未知 ID 不应新建子agent：%+v", s.Subagents)
	}
	s = Reduce(s, SubagentHistoryFailed{ID: "sub-1", Error: "读取子会话：权限不足"})
	if s.Subagents[0].Error != "读取子会话：权限不足" {
		t.Fatalf("加载失败未记录：%+v", s.Subagents[0])
	}
}

// TestSubagentHistoryLoadedKeepsLiveBlocks 确认历史加载不覆盖已有的 live 块。
func TestSubagentHistoryLoadedKeepsLiveBlocks(t *testing.T) {
	var s SessionState
	s = Reduce(s, SubagentEvent{ID: "sub-1", Status: SubagentRunning, Event: MessageEnded{
		Message: Message{Role: RoleAssistant, Text: "live 输出"},
	}})
	s = Reduce(s, SubagentHistoryLoaded{ID: "sub-1", Messages: []Message{
		{Role: RoleUser, Text: "历史问题"},
	}})
	if got := kinds(s.Subagents[0].State); !reflect.DeepEqual(got, []BlockKind{BlockAssistant}) {
		t.Fatalf("live 块被历史覆盖：%v", got)
	}
	if s.Subagents[0].State.Blocks[0].Text != "live 输出" {
		t.Fatalf("live 正文被覆盖：%q", s.Subagents[0].State.Blocks[0].Text)
	}
}

// TestRestoreClearsSubagents 确认快照还原不携带子agent（子agent 的历史同样走 Restore）。
func TestRestoreClearsSubagents(t *testing.T) {
	s := SessionState{Subagents: []SubagentState{{ID: "sub-1", Status: SubagentRunning}}}
	restored := Restore(nil)
	if len(restored.Subagents) != 0 {
		t.Fatalf("还原结果不应有子agent：%+v", restored.Subagents)
	}
	// 原状态不受影响，Reduce 之外的路径不修改调用方数据。
	if len(s.Subagents) != 1 {
		t.Fatalf("Restore 修改了输入状态：%+v", s.Subagents)
	}
}

func TestRestoreSkipsEmptyAssistant(t *testing.T) {
	s := Restore([]Message{
		{Role: RoleAssistant, ToolCalls: []ToolCall{{ID: "call_1", Name: "bash"}}},
		{Role: RoleToolResult, ToolCallID: "call_1", ToolName: "bash", Text: "ok"},
	})
	if got := kinds(s); !reflect.DeepEqual(got, []BlockKind{BlockTool}) {
		t.Fatalf("块类型 = %v，期望 [tool]", got)
	}
}

func TestRestoreToolArgsAndCancelled(t *testing.T) {
	s := Restore([]Message{
		{Role: RoleAssistant, Text: "跑测试", ToolCalls: []ToolCall{
			{ID: "c1", Name: "bash", Arguments: "go test ./..."},
		}},
		{Role: RoleToolResult, ToolCallID: "c1", ToolName: "bash", Text: "ok"},
		{Role: RoleAssistant, Text: "再试", ToolCalls: []ToolCall{
			{ID: "c2", Name: "bash", Arguments: "make"},
		}},
	})
	if got := kinds(s); !reflect.DeepEqual(got, []BlockKind{BlockAssistant, BlockTool, BlockAssistant, BlockTool}) {
		t.Fatalf("块类型 = %v", got)
	}
	if s.Blocks[1].ToolArgs != "go test ./..." || s.Blocks[1].ToolOutput != "ok" ||
		s.Blocks[1].Tool != ToolCompleted {
		t.Fatalf("工具结果未回填命令：%+v", s.Blocks[1])
	}
	if s.Blocks[3].ToolArgs != "make" || s.Blocks[3].Tool != ToolCancelled {
		t.Fatalf("无结果的调用应显示命令并标记中止：%+v", s.Blocks[3])
	}
}
