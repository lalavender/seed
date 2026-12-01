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
