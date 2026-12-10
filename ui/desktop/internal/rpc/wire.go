// Package rpc 把 fixtures 下的 JSONL 线路记录解码为请求、响应或规范化领域事件。
// 线路知识只存在于本包；界面其余部分不解析原始 JSON。
package rpc

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"sort"

	"seed-desktop/internal/domain"
)

// Kind 是解码后记录的类别。
type Kind string

const (
	KindRequest  Kind = "request"
	KindResponse Kind = "response"
	KindEvent    Kind = "event"
	KindIgnored  Kind = "ignored"
)

// Request 是客户端请求的归一化形式；只保留桌面端关心的字段。
type Request struct {
	Type     string
	ID       string
	Message  string
	Provider string
	ModelID  string
	Value    string
}

// Response 是服务端响应的归一化形式。
type Response struct {
	ID      string
	Command string
	Success bool
	Data    json.RawMessage
	Error   string
}

// Record 是一条 JSONL 行解码后的结果；Kind 决定哪个字段有值。
type Record struct {
	Kind     Kind
	Request  *Request
	Response *Response
	Event    domain.Event
}

// requestWire 是请求的线路形状；未知字段被忽略。
type requestWire struct {
	Type     string `json:"type"`
	ID       string `json:"id"`
	Message  string `json:"message"`
	Provider string `json:"provider"`
	ModelID  string `json:"modelId"`
	Value    string `json:"value"`
}

// responseWire 是响应的线路形状。
type responseWire struct {
	Type    string          `json:"type"`
	ID      string          `json:"id"`
	Command string          `json:"command"`
	Success bool            `json:"success"`
	Data    json.RawMessage `json:"data"`
	Error   string          `json:"error"`
}

// messageWire 是 user/assistant/toolResult 消息共用的线路形状。
type messageWire struct {
	Role         string          `json:"role"`
	Content      json.RawMessage `json:"content"`
	ToolCallID   string          `json:"toolCallId"`
	ToolName     string          `json:"toolName"`
	Details      json.RawMessage `json:"details"`
	IsError      bool            `json:"isError"`
	StopReason   string          `json:"stopReason"`
	ErrorMessage string          `json:"errorMessage"`
	Timestamp    int64           `json:"timestamp"`
	DurationMs   int64           `json:"durationMs"`
}

// contentPartWire 是 content 数组中的一段。
type contentPartWire struct {
	Type      string          `json:"type"`
	Text      string          `json:"text"`
	Thinking  string          `json:"thinking"`
	ID        string          `json:"id"`
	Name      string          `json:"name"`
	Arguments json.RawMessage `json:"arguments"`
	Data      string          `json:"data"`
	MimeType  string          `json:"mimeType"`
}

// toolCallWire 是助手消息里的工具调用。
type toolCallWire struct {
	ID        string          `json:"id"`
	Name      string          `json:"name"`
	Arguments json.RawMessage `json:"arguments"`
}

// agentToolResultWire 是工具执行结果。
type agentToolResultWire struct {
	Content json.RawMessage `json:"content"`
	Details json.RawMessage `json:"details"`
}

// assistantEventWire 覆盖 assistantMessageEvent 的所有变体；未用字段为零值。
type assistantEventWire struct {
	Type         string        `json:"type"`
	ContentIndex int           `json:"contentIndex"`
	Delta        string        `json:"delta"`
	Content      string        `json:"content"`
	ToolCall     *toolCallWire `json:"toolCall"`
	Reason       string        `json:"reason"`
}

// messageEventWire 覆盖 message_start、message_update 与 message_end。
type messageEventWire struct {
	Message               messageWire         `json:"message"`
	AssistantMessageEvent *assistantEventWire `json:"assistantMessageEvent"`
}

// agentEndWire 覆盖 agent_end。
type agentEndWire struct {
	Messages  []messageWire `json:"messages"`
	WillRetry bool          `json:"willRetry"`
}

// turnEndWire 覆盖 turn_end。
type turnEndWire struct {
	Message     messageWire   `json:"message"`
	ToolResults []messageWire `json:"toolResults"`
}

// toolExecWire 覆盖 tool_execution_start/update/end。
type toolExecWire struct {
	ToolCallID    string               `json:"toolCallId"`
	ToolName      string               `json:"toolName"`
	Args          json.RawMessage      `json:"args"`
	PartialResult *agentToolResultWire `json:"partialResult"`
	Result        *agentToolResultWire `json:"result"`
	IsError       bool                 `json:"isError"`
}

// queueWire 覆盖 queue_update；服务端发送的是排队消息文本，而非消息对象。
type queueWire struct {
	Steering []string `json:"steering"`
	FollowUp []string `json:"followUp"`
}

// compactionEndWire 覆盖 compaction_end。
type compactionEndWire struct {
	Reason       string `json:"reason"`
	Aborted      bool   `json:"aborted"`
	WillRetry    bool   `json:"willRetry"`
	ErrorMessage string `json:"errorMessage"`
}

// retryStartWire 覆盖 auto_retry_start。
type retryStartWire struct {
	Attempt      int    `json:"attempt"`
	MaxAttempts  int    `json:"maxAttempts"`
	DelayMs      int    `json:"delayMs"`
	ErrorMessage string `json:"errorMessage"`
}

// retryEndWire 覆盖 auto_retry_end。
type retryEndWire struct {
	Success    bool   `json:"success"`
	Attempt    int    `json:"attempt"`
	FinalError string `json:"finalError"`
}

// sessionInfoWire 覆盖 session_info_changed；name 可为 null。
type sessionInfoWire struct {
	Name *string `json:"name"`
}

// thinkingLevelWire 覆盖 thinking_level_changed。
type thinkingLevelWire struct {
	Level string `json:"level"`
}

// extensionUIWire 覆盖 extension_ui_request；customEvent 额外携带自定义类型与 payload。
type extensionUIWire struct {
	ID         string          `json:"id"`
	Method     string          `json:"method"`
	Title      string          `json:"title"`
	Message    string          `json:"message"`
	Options    []string        `json:"options"`
	StatusKey  string          `json:"statusKey"`
	StatusText *string         `json:"statusText"`
	NotifyType string          `json:"notifyType"`
	CustomType string          `json:"customType"`
	Payload    json.RawMessage `json:"payload"`
}

// subagentWire 覆盖 customEvent 的 subagent payload；event 是子会话的完整会话事件，
// 由解码器递归解析为 domain.Event；model 只有开始事件会带。
type subagentWire struct {
	ID          string             `json:"id"`
	Description string             `json:"description"`
	Status      string             `json:"status"`
	SessionPath string             `json:"sessionPath"`
	Error       string             `json:"error"`
	Model       *subagentModelWire `json:"model"`
	Event       json.RawMessage    `json:"event"`
}

// subagentModelWire 是子会话模型的线路形状；name 只有 live 事件会带。
type subagentModelWire struct {
	Provider string `json:"provider"`
	ID       string `json:"id"`
	Name     string `json:"name"`
}

// extensionErrorWire 覆盖 extension_error。
type extensionErrorWire struct {
	ExtensionPath string `json:"extensionPath"`
	Error         string `json:"error"`
}

// messageFromWire 把线路消息转换为领域消息。
func messageFromWire(w messageWire) domain.Message {
	text, thinking, calls, images := contentParts(w.Content)
	toolDiff := ""
	if w.Role == string(domain.RoleToolResult) {
		toolDiff = detailsDiff(w.Details)
	}
	return domain.Message{
		Role:         domain.Role(w.Role),
		Text:         text,
		Images:       images,
		Thinking:     thinking,
		ToolCalls:    calls,
		ToolCallID:   w.ToolCallID,
		ToolName:     w.ToolName,
		ToolDiff:     toolDiff,
		IsError:      w.IsError,
		StopReason:   w.StopReason,
		ErrorMessage: w.ErrorMessage,
		Timestamp:    w.Timestamp,
		DurationMs:   w.DurationMs,
	}
}

// messagesFromWire 批量转换消息。
func messagesFromWire(ws []messageWire) []domain.Message {
	out := make([]domain.Message, len(ws))
	for i, w := range ws {
		out[i] = messageFromWire(w)
	}
	return out
}

// DecodeMessage 解码一条完整消息对象；会话文件与 get_messages 共用同一形状。
func DecodeMessage(raw json.RawMessage) (domain.Message, error) {
	var w messageWire
	if err := json.Unmarshal(raw, &w); err != nil {
		return domain.Message{}, fmt.Errorf("解码消息：%w", err)
	}
	return messageFromWire(w), nil
}

// DecodeMessages 解码 get_messages 等响应数据中的 messages 数组。
func DecodeMessages(data json.RawMessage) ([]domain.Message, error) {
	var w struct {
		Messages []messageWire `json:"messages"`
	}
	if err := json.Unmarshal(data, &w); err != nil {
		return nil, fmt.Errorf("解码消息列表：%w", err)
	}
	return messagesFromWire(w.Messages), nil
}

// contentParts 解析 content：字符串或 text/thinking/toolCall/image 数组。
func contentParts(raw json.RawMessage) (text, thinking string, calls []domain.ToolCall, images []domain.Image) {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || string(trimmed) == "null" {
		return "", "", nil, nil
	}
	if trimmed[0] == '"' {
		var s string
		if json.Unmarshal(trimmed, &s) == nil {
			text = s
		}
		return text, "", nil, nil
	}
	var parts []contentPartWire
	if json.Unmarshal(trimmed, &parts) != nil {
		return "", "", nil, nil
	}
	for _, p := range parts {
		switch p.Type {
		case "text":
			text += p.Text
		case "thinking":
			thinking += p.Thinking
		case "toolCall":
			calls = append(calls, domain.ToolCall{ID: p.ID, Name: p.Name, Arguments: summarizeArgs(p.Arguments)})
		case "image":
			data, err := base64.StdEncoding.DecodeString(p.Data)
			if err != nil || len(data) == 0 {
				text += "[图片]"
				continue
			}
			sum := sha256.Sum256(data)
			images = append(images, domain.Image{
				MimeType: p.MimeType,
				Data:     data,
				Key:      hex.EncodeToString(sum[:]),
			})
		}
	}
	return text, thinking, calls, images
}

// toolCallFromWire 转换单个工具调用。
func toolCallFromWire(w toolCallWire) domain.ToolCall {
	return domain.ToolCall{ID: w.ID, Name: w.Name, Arguments: summarizeArgs(w.Arguments)}
}

// toolResultText 提取工具结果中的文本。
func toolResultText(w *agentToolResultWire) string {
	if w == nil {
		return ""
	}
	text, _, _, _ := contentParts(w.Content)
	return text
}

// toolResultDiff 提取工具结果 details 里的 diff；没有时返回空串。
func toolResultDiff(w *agentToolResultWire) string {
	if w == nil {
		return ""
	}
	return detailsDiff(w.Details)
}

// detailsDiff 读取 details.diff；缺失或不是字符串时返回空串。
func detailsDiff(raw json.RawMessage) string {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || string(trimmed) == "null" {
		return ""
	}
	var details struct {
		Diff string `json:"diff"`
	}
	if json.Unmarshal(trimmed, &details) != nil {
		return ""
	}
	return details.Diff
}

// summarizeArgs 把工具参数对象格式化为卡片上的一行摘要。
func summarizeArgs(raw json.RawMessage) string {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || string(trimmed) == "null" {
		return ""
	}
	var args map[string]json.RawMessage
	if json.Unmarshal(trimmed, &args) != nil {
		return ""
	}
	if command, ok := jsonString(args["command"]); ok {
		return command
	}
	keys := make([]string, 0, len(args))
	for key := range args {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	for _, key := range keys {
		if value, ok := jsonString(args[key]); ok {
			return key + ": " + value
		}
	}
	for _, key := range keys {
		if len(args[key]) > 0 {
			return key + ": " + string(args[key])
		}
	}
	return ""
}

// jsonString 在值确实是字符串时返回它。
func jsonString(raw json.RawMessage) (string, bool) {
	if len(raw) == 0 {
		return "", false
	}
	var s string
	if json.Unmarshal(raw, &s) != nil {
		return "", false
	}
	return s, true
}
