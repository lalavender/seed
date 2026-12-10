package rpc

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"

	"seed-desktop/internal/domain"
)

// requests 是 schema 中全部客户端请求类型；用于和事件区分。
var requests = map[string]bool{
	"prompt": true, "steer": true, "follow_up": true, "abort": true,
	"new_session": true, "get_state": true, "set_model": true, "cycle_model": true,
	"get_available_models": true, "set_thinking_level": true, "cycle_thinking_level": true,
	"set_steering_mode": true, "set_follow_up_mode": true, "compact": true,
	"set_auto_compaction": true, "set_auto_retry": true, "abort_retry": true,
	"bash": true, "abort_bash": true, "get_session_stats": true, "export_html": true,
	"switch_session": true, "fork": true, "clone": true, "get_fork_messages": true,
	"get_last_assistant_text": true, "set_session_name": true, "get_messages": true,
	"get_commands": true, "hello": true, "list_sessions": true, "get_auth_status": true,
	"get_trust": true, "set_trust": true, "extension_ui_response": true,
	"list_plugins": true, "set_plugin_enabled": true, "delete_plugin": true,
	"add_skill": true, "get_session_messages": true, "get_model_catalog": true,
	"save_custom_model": true, "delete_custom_provider": true, "test_model": true,
}

// eventTypes 是 schema 中全部会话事件类型。
var eventTypes = map[string]bool{
	"agent_start": true, "agent_end": true, "turn_start": true, "turn_end": true,
	"message_start": true, "message_update": true, "message_end": true,
	"tool_execution_start": true, "tool_execution_update": true, "tool_execution_end": true,
	"queue_update": true, "compaction_start": true, "compaction_end": true,
	"auto_retry_start": true, "auto_retry_end": true, "session_info_changed": true,
	"thinking_level_changed": true, "extension_ui_request": true, "extension_error": true,
}

// DecodeLine 解码一行 JSONL 记录。
// 未知的请求或事件类型返回 KindIgnored 且不报错，保证新版服务端新增事件不会打断旧界面。
func DecodeLine(line []byte) (Record, error) {
	var envelope struct {
		Type string `json:"type"`
	}
	if err := json.Unmarshal(line, &envelope); err != nil {
		return Record{}, fmt.Errorf("解码 RPC 行：%w", err)
	}
	switch {
	case envelope.Type == "":
		return Record{}, fmt.Errorf("解码 RPC 行：缺少 type")
	case envelope.Type == "response":
		return decodeResponse(line)
	case requests[envelope.Type]:
		return decodeRequest(line)
	case eventTypes[envelope.Type]:
		return decodeEvent(line, envelope.Type)
	default:
		return Record{Kind: KindIgnored}, nil
	}
}

// decodeRequest 解码请求记录。
func decodeRequest(line []byte) (Record, error) {
	var w requestWire
	if err := json.Unmarshal(line, &w); err != nil {
		return Record{}, fmt.Errorf("解码请求：%w", err)
	}
	return Record{
		Kind: KindRequest,
		Request: &Request{
			Type:     w.Type,
			ID:       w.ID,
			Message:  w.Message,
			Provider: w.Provider,
			ModelID:  w.ModelID,
			Value:    w.Value,
		},
	}, nil
}

// decodeResponse 解码响应记录。
func decodeResponse(line []byte) (Record, error) {
	var w responseWire
	if err := json.Unmarshal(line, &w); err != nil {
		return Record{}, fmt.Errorf("解码响应：%w", err)
	}
	return Record{
		Kind: KindResponse,
		Response: &Response{
			ID:      w.ID,
			Command: w.Command,
			Success: w.Success,
			Data:    w.Data,
			Error:   w.Error,
		},
	}, nil
}

// decodeEvent 解码事件记录为领域事件。
func decodeEvent(line []byte, eventType string) (Record, error) {
	var ev domain.Event
	switch eventType {
	case "agent_start":
		ev = domain.AgentStarted{}
	case "agent_end":
		var w agentEndWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.AgentEnded{Messages: messagesFromWire(w.Messages), WillRetry: w.WillRetry}
	case "turn_start":
		ev = domain.TurnStarted{}
	case "turn_end":
		var w turnEndWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.TurnEnded{
			Message:     messageFromWire(w.Message),
			ToolResults: messagesFromWire(w.ToolResults),
		}
	case "message_start", "message_end":
		var w messageEventWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		message := messageFromWire(w.Message)
		if eventType == "message_start" {
			ev = domain.MessageStarted{Message: message}
		} else {
			ev = domain.MessageEnded{Message: message}
		}
	case "message_update":
		var w messageEventWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.MessageUpdated{
			Message: messageFromWire(w.Message),
			Update:  assistantUpdateFromWire(w.AssistantMessageEvent),
		}
	case "tool_execution_start":
		var w toolExecWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.ToolExecutionStarted{
			ToolCallID: w.ToolCallID,
			ToolName:   w.ToolName,
			Args:       summarizeArgs(w.Args),
		}
	case "tool_execution_update":
		var w toolExecWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.ToolExecutionUpdated{
			ToolCallID: w.ToolCallID,
			ToolName:   w.ToolName,
			Output:     toolResultText(w.PartialResult),
			Diff:       toolResultDiff(w.PartialResult),
		}
	case "tool_execution_end":
		var w toolExecWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.ToolExecutionEnded{
			ToolCallID: w.ToolCallID,
			ToolName:   w.ToolName,
			Output:     toolResultText(w.Result),
			Diff:       toolResultDiff(w.Result),
			IsError:    w.IsError,
		}
	case "queue_update":
		var w queueWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.QueueUpdated{
			Steering: w.Steering,
			FollowUp: w.FollowUp,
		}
	case "compaction_start":
		var w compactionEndWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.CompactionStarted{Reason: w.Reason}
	case "compaction_end":
		var w compactionEndWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.CompactionEnded{
			Reason:       w.Reason,
			Aborted:      w.Aborted,
			WillRetry:    w.WillRetry,
			ErrorMessage: w.ErrorMessage,
		}
	case "auto_retry_start":
		var w retryStartWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.AutoRetryStarted{
			Attempt:      w.Attempt,
			MaxAttempts:  w.MaxAttempts,
			DelayMs:      w.DelayMs,
			ErrorMessage: w.ErrorMessage,
		}
	case "auto_retry_end":
		var w retryEndWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.AutoRetryEnded{Success: w.Success, Attempt: w.Attempt, FinalError: w.FinalError}
	case "session_info_changed":
		var w sessionInfoWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		name := ""
		if w.Name != nil {
			name = *w.Name
		}
		ev = domain.SessionRenamed{Name: name}
	case "thinking_level_changed":
		var w thinkingLevelWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.ThinkingLevelChanged{Level: w.Level}
	case "extension_ui_request":
		var w extensionUIWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		if w.Method == "customEvent" {
			// customEvent 是扩展广播的结构化事件，不进入待响应请求；
			// 未知 customType 忽略，保证新版扩展新增事件不会打断旧界面。
			if w.CustomType != "subagent" {
				return Record{Kind: KindIgnored}, nil
			}
			subagent, err := subagentFromPayload(w.Payload)
			if err != nil {
				return Record{}, eventError(eventType, err)
			}
			return Record{Kind: KindEvent, Event: subagent}, nil
		}
		ev = domain.ExtensionUIRequested{
			ID:         w.ID,
			Method:     w.Method,
			Title:      w.Title,
			Message:    w.Message,
			Options:    w.Options,
			StatusKey:  w.StatusKey,
			StatusText: w.StatusText,
			NotifyType: w.NotifyType,
		}
	case "extension_error":
		var w extensionErrorWire
		if err := json.Unmarshal(line, &w); err != nil {
			return Record{}, eventError(eventType, err)
		}
		ev = domain.ExtensionFailed{ExtensionPath: w.ExtensionPath, Error: w.Error}
	default:
		return Record{Kind: KindIgnored}, nil
	}
	return Record{Kind: KindEvent, Event: ev}, nil
}

// assistantUpdateFromWire 转换 assistantMessageEvent；未知增量类型保留原始枚举，由 reducer 忽略。
func assistantUpdateFromWire(w *assistantEventWire) domain.AssistantUpdate {
	if w == nil {
		return domain.AssistantUpdate{}
	}
	u := domain.AssistantUpdate{
		Kind:         domain.UpdateKind(w.Type),
		ContentIndex: w.ContentIndex,
		Delta:        w.Delta,
		Content:      w.Content,
		Reason:       w.Reason,
	}
	if w.ToolCall != nil {
		tc := toolCallFromWire(*w.ToolCall)
		u.ToolCall = &tc
	}
	return u
}

// subagentFromPayload 把 customEvent 的 subagent payload 解析为领域事件。
// 内部 event 是子会话的完整会话事件，交给 DecodeLine 走同一套解码；
// 形状不合法时返回错误，由调用方包装成解码错误，避免界面静默丢掉事件。
func subagentFromPayload(raw json.RawMessage) (domain.SubagentEvent, error) {
	var w subagentWire
	if err := json.Unmarshal(raw, &w); err != nil {
		return domain.SubagentEvent{}, fmt.Errorf("解码 subagent payload：%w", err)
	}
	if w.ID == "" {
		return domain.SubagentEvent{}, errors.New("subagent payload 缺少 id")
	}
	status := domain.SubagentStatus(w.Status)
	switch status {
	case domain.SubagentRunning, domain.SubagentCompleted, domain.SubagentFailed:
	default:
		return domain.SubagentEvent{}, fmt.Errorf("subagent status 非法：%q", w.Status)
	}
	ev := domain.SubagentEvent{
		ID:          w.ID,
		Description: w.Description,
		Status:      status,
		SessionPath: w.SessionPath,
		Error:       w.Error,
	}
	if w.Model != nil {
		ev.Model = &domain.SubagentModel{
			Provider: w.Model.Provider,
			ID:       w.Model.ID,
			Name:     w.Model.Name,
		}
	}
	if inner := bytes.TrimSpace(w.Event); len(inner) > 0 && !bytes.Equal(inner, []byte("null")) {
		rec, err := DecodeLine(inner)
		if err != nil {
			return domain.SubagentEvent{}, fmt.Errorf("解码 subagent 内部事件：%w", err)
		}
		// 内部记录不是会话事件（如未来的响应形状）时按忽略处理，元数据仍然生效。
		ev.Event = rec.Event
	}
	return ev, nil
}

// eventError 包装事件解码错误，带上事件类型便于定位。
func eventError(eventType string, err error) error {
	return fmt.Errorf("解码事件 %s：%w", eventType, err)
}
