package domain

import (
	"fmt"
	"strings"
	"testing"
)

func perfMessages(n int) []Message {
	msgs := make([]Message, 0, n)
	text := strings.Repeat("这是一段回答正文，用于还原大型会话。\n", 20)
	for i := 0; i < n; i++ {
		switch i % 4 {
		case 0:
			msgs = append(msgs, Message{Role: RoleUser, Text: fmt.Sprintf("问题 %d\n%s", i, text[:60])})
		case 1:
			msgs = append(msgs, Message{Role: RoleAssistant, Text: text, Thinking: strings.Repeat("思考 ", 40), ToolCalls: []ToolCall{{ID: fmt.Sprintf("t%d", i), Name: "bash", Arguments: "go test ./..."}}})
		case 2:
			msgs = append(msgs, Message{Role: RoleToolResult, ToolCallID: fmt.Sprintf("t%d", i-1), ToolName: "bash", Text: strings.Repeat("output line\n", 40)})
		case 3:
			msgs = append(msgs, Message{Role: RoleAssistant, Text: text})
		}
	}
	return msgs
}

func BenchmarkPerfRestore1000(b *testing.B) {
	msgs := perfMessages(1000)
	b.ReportAllocs()
	b.ResetTimer()
	for b.Loop() {
		_ = Restore(msgs)
	}
}

func BenchmarkPerfReduceStreamingUpdate(b *testing.B) {
	body := strings.Repeat("流式回答的正文内容，**加粗** 与 `code`。\n", 500)
	state := SessionState{Stream: StreamStreaming}
	n := 0
	b.ReportAllocs()
	b.ResetTimer()
	for b.Loop() {
		n += 64
		if n > len(body) {
			n = 64
			state = SessionState{Stream: StreamStreaming}
		}
		ev := MessageUpdated{
			Message: Message{Role: RoleAssistant, Text: body[:n]},
			Update:  AssistantUpdate{Kind: UpdateTextDelta, Delta: body[n-64 : n]},
		}
		state = Reduce(state, ev)
	}
}

func BenchmarkPerfReduceManyTools(b *testing.B) {
	state := SessionState{Stream: StreamStreaming}
	for i := 0; i < 500; i++ {
		state = Reduce(state, ToolExecutionStarted{ToolCallID: fmt.Sprintf("t%d", i), ToolName: "bash", Args: "go test ./..."})
	}
	b.ReportAllocs()
	b.ResetTimer()
	for b.Loop() {
		state = Reduce(state, ToolExecutionUpdated{ToolCallID: "t250", ToolName: "bash", Output: strings.Repeat("output\n", 50)})
	}
}
