package rpc

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"
)

func perfMessageLine(text, thinking string, calls []map[string]any) []byte {
	content := []any{}
	if text != "" {
		content = append(content, map[string]any{"type": "text", "text": text})
	}
	if thinking != "" {
		content = append(content, map[string]any{"type": "thinking", "thinking": thinking})
	}
	for _, call := range calls {
		content = append(content, map[string]any{"type": "toolCall", "id": call["id"], "name": call["name"], "arguments": call["arguments"]})
	}
	msg := map[string]any{"role": "assistant", "content": content, "stopReason": "stop", "timestamp": 1}
	line, _ := json.Marshal(map[string]any{"type": "message_update", "message": msg, "assistantMessageEvent": map[string]any{"type": "text_delta", "delta": "x"}})
	return line
}

func BenchmarkPerfDecodeUpdate1K(b *testing.B) {
	line := perfMessageLine(strings.Repeat("回答", 256), "", nil)
	b.SetBytes(int64(len(line)))
	b.ReportAllocs()
	for b.Loop() {
		if _, err := DecodeLine(line); err != nil {
			b.Fatal(err)
		}
	}
}

func BenchmarkPerfDecodeUpdate64K(b *testing.B) {
	line := perfMessageLine(strings.Repeat("回答", 16384), "", nil)
	b.SetBytes(int64(len(line)))
	b.ReportAllocs()
	for b.Loop() {
		if _, err := DecodeLine(line); err != nil {
			b.Fatal(err)
		}
	}
}

func BenchmarkPerfDecodeThinking64K(b *testing.B) {
	line := perfMessageLine("", strings.Repeat("思考", 16384), nil)
	b.SetBytes(int64(len(line)))
	b.ReportAllocs()
	for b.Loop() {
		if _, err := DecodeLine(line); err != nil {
			b.Fatal(err)
		}
	}
}

func BenchmarkPerfDecodeToolUpdate64K(b *testing.B) {
	line, _ := json.Marshal(map[string]any{
		"type": "tool_execution_update", "toolCallId": "t1", "toolName": "bash",
		"partialResult": map[string]any{"content": []any{map[string]any{"type": "text", "text": strings.Repeat("output line\n", 5000)}}},
	})
	b.SetBytes(int64(len(line)))
	b.ReportAllocs()
	for b.Loop() {
		if _, err := DecodeLine(line); err != nil {
			b.Fatal(err)
		}
	}
}

func BenchmarkPerfDecodeMessages1000(b *testing.B) {
	msgs := make([]any, 0, 1000)
	text := strings.Repeat("回答正文内容。", 80)
	for i := 0; i < 1000; i++ {
		role := "assistant"
		content := []any{map[string]any{"type": "text", "text": text}}
		if i%4 == 0 {
			role = "user"
			content = []any{map[string]any{"type": "text", "text": "问题"}}
		}
		msgs = append(msgs, map[string]any{"role": role, "content": content, "timestamp": i})
	}
	data, _ := json.Marshal(map[string]any{"messages": msgs})
	b.SetBytes(int64(len(data)))
	b.ReportAllocs()
	for b.Loop() {
		if _, err := DecodeMessages(data); err != nil {
			b.Fatal(err)
		}
	}
}

func BenchmarkPerfDecodeResponseList100(b *testing.B) {
	sessions := make([]any, 0, 100)
	for i := 0; i < 100; i++ {
		sessions = append(sessions, map[string]any{
			"path": fmt.Sprintf("/tmp/s%d.jsonl", i), "id": fmt.Sprintf("id%d", i), "cwd": "/tmp",
			"created": "2026-01-01T00:00:00Z", "modified": "2026-01-02T00:00:00Z",
			"messageCount": 100, "name": "会话", "firstMessage": "问题",
		})
	}
	line, _ := json.Marshal(map[string]any{"type": "response", "id": "d1", "command": "list_sessions", "success": true, "data": map[string]any{"sessions": sessions}})
	b.SetBytes(int64(len(line)))
	b.ReportAllocs()
	for b.Loop() {
		if _, err := DecodeLine(line); err != nil {
			b.Fatal(err)
		}
	}
}
