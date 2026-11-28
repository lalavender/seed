//go:build js

package fake

import (
	"time"

	"seed-desktop/internal/domain"
)

// NewPreview 返回浏览器预览用的内置事件流，不依赖文件系统与子进程。
func NewPreview() *Client {
	return newWithEvents(previewEvents(), 45*time.Millisecond)
}

func previewEvents() []domain.Event {
	user := domain.Message{Role: domain.RoleUser, Text: "先跑测试，然后总结差分渲染的结论"}
	thinking := "先确认基线，再读关键行缓存逻辑，最后给出结论。"
	part1 := domain.Message{
		Role:     domain.RoleAssistant,
		Thinking: thinking,
		Text:     "先跑一遍相关测试，确认基线。",
	}
	toolResult := domain.Message{
		Role:       domain.RoleToolResult,
		ToolCallID: "call_preview",
		ToolName:   "bash",
		Text:       "ok  seed/ui/tui  0.84s",
	}
	finalText := "基线通过。\n\n## 结论\n\n差分渲染按**行**比较，只重写 `first_changed..last_changed`；" +
		"每行以 reset 收尾，避免 SGR 状态跨行泄漏。\n\n" +
		"```py\nfirst, last = changed_range(previous_lines, lines)\nif first <= last:\n    redraw(first, last)\n```\n\n" +
		"行是不可分单元，字符级 diff 的复杂度不值得。"
	final := domain.Message{Role: domain.RoleAssistant, Text: finalText}

	return []domain.Event{
		domain.AgentStarted{},
		domain.TurnStarted{},
		domain.MessageStarted{Message: user},
		domain.MessageEnded{Message: user},
		domain.MessageStarted{Message: domain.Message{Role: domain.RoleAssistant, Thinking: thinking}},
		domain.MessageUpdated{Message: part1, Update: domain.AssistantUpdate{Kind: domain.UpdateThinkingEnd, Content: thinking}},
		domain.MessageUpdated{Message: part1, Update: domain.AssistantUpdate{Kind: domain.UpdateTextDelta, Delta: part1.Text}},
		domain.MessageEnded{Message: part1},
		domain.ToolExecutionStarted{ToolCallID: "call_preview", ToolName: "bash", Args: "go test ./ui/tui/..."},
		domain.ToolExecutionEnded{ToolCallID: "call_preview", ToolName: "bash", Output: toolResult.Text},
		domain.MessageStarted{Message: toolResult},
		domain.MessageEnded{Message: toolResult},
		domain.TurnEnded{Message: part1, ToolResults: []domain.Message{toolResult}},
		domain.TurnStarted{},
		domain.MessageStarted{Message: domain.Message{Role: domain.RoleAssistant}},
		domain.MessageUpdated{Message: final, Update: domain.AssistantUpdate{Kind: domain.UpdateTextDelta, Delta: finalText}},
		domain.MessageEnded{Message: final},
		domain.TurnEnded{Message: final},
		domain.AgentEnded{},
	}
}
