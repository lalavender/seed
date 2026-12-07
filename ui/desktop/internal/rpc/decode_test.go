package rpc

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"seed-desktop/internal/domain"
)

// readFixture 读取 fixtures 下某个场景的 server.jsonl。
func readFixture(t *testing.T, scenario string) []string {
	t.Helper()
	path := filepath.Join("fixtures", scenario, "server.jsonl")
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("读取 fixture：%v", err)
	}
	return strings.Split(strings.TrimSpace(string(data)), "\n")
}

// decodeAll 解码 fixture 的所有行。
func decodeAll(t *testing.T, scenario string) []Record {
	t.Helper()
	lines := readFixture(t, scenario)
	records := make([]Record, 0, len(lines))
	for _, line := range lines {
		rec, err := DecodeLine([]byte(line))
		if err != nil {
			t.Fatalf("解码 %s：%v", scenario, err)
		}
		records = append(records, rec)
	}
	return records
}

// eventType 返回领域事件的 Go 类型名，用于断言事件顺序。
func eventType(ev domain.Event) string {
	return fmt.Sprintf("%T", ev)
}

func TestDecodeTextStreamSequence(t *testing.T) {
	records := decodeAll(t, "text_stream")
	if records[0].Kind != KindResponse {
		t.Fatalf("首行类别 = %q，期望 response", records[0].Kind)
	}
	if records[0].Response.Command != "prompt" || !records[0].Response.Success {
		t.Fatalf("响应 = %+v", records[0].Response)
	}
	var eventRecords []Record
	for _, rec := range records[1:] {
		if rec.Kind == KindEvent {
			eventRecords = append(eventRecords, rec)
		}
	}
	want := []string{
		"domain.AgentStarted",
		"domain.TurnStarted",
		"domain.MessageStarted",
		"domain.MessageEnded",
		"domain.MessageStarted",
		"domain.MessageUpdated",
		"domain.MessageUpdated",
		"domain.MessageUpdated",
		"domain.MessageUpdated",
		"domain.MessageEnded",
		"domain.TurnEnded",
		"domain.AgentEnded",
	}
	if len(eventRecords) != len(want) {
		t.Fatalf("事件数 = %d，期望 %d", len(eventRecords), len(want))
	}
	for i, name := range want {
		if got := eventType(eventRecords[i].Event); got != name {
			t.Fatalf("第 %d 个事件 = %s，期望 %s", i, got, name)
		}
	}
	start := eventRecords[2].Event.(domain.MessageStarted)
	if start.Message.Role != domain.RoleUser || start.Message.Text != "用一句话解释差分渲染" {
		t.Fatalf("用户消息 = %+v", start.Message)
	}
	end := eventRecords[9].Event.(domain.MessageEnded)
	if end.Message.Text != "差分渲染只重写变化的行。" || end.Message.StopReason != "stop" {
		t.Fatalf("助手消息 = %+v", end.Message)
	}
}

func TestDecodeToolCall(t *testing.T) {
	records := decodeAll(t, "tool_call")
	var start domain.ToolExecutionStarted
	var update domain.ToolExecutionUpdated
	var end domain.ToolExecutionEnded
	var callEnd domain.MessageUpdated
	for _, rec := range records {
		switch ev := rec.Event.(type) {
		case domain.ToolExecutionStarted:
			start = ev
		case domain.ToolExecutionUpdated:
			update = ev
		case domain.ToolExecutionEnded:
			end = ev
		case domain.MessageUpdated:
			if ev.Update.Kind == domain.UpdateToolCallEnd {
				callEnd = ev
			}
		}
	}
	if start.ToolName != "bash" || start.Args != "go test ./..." {
		t.Fatalf("工具开始 = %+v", start)
	}
	if update.Output != "ok  seed/ui/tui  0.84s" {
		t.Fatalf("工具部分输出 = %q", update.Output)
	}
	if end.Output != "ok  seed/ui/tui  0.84s" || end.IsError {
		t.Fatalf("工具结束 = %+v", end)
	}
	if callEnd.Update.ToolCall == nil || callEnd.Update.ToolCall.ID != "call_1" || callEnd.Update.ToolCall.Arguments != "go test ./..." {
		t.Fatalf("tool_call_end = %+v", callEnd.Update.ToolCall)
	}
}

func TestDecodeEditDiff(t *testing.T) {
	line := `{"type":"tool_execution_end","toolCallId":"call_1","toolName":"edit","result":{"content":[{"type":"text","text":"Successfully replaced 1 block(s) in a.go."}],"details":{"diff":"-1 old\n+1 new"}},"isError":false}`
	rec, err := DecodeLine([]byte(line))
	if err != nil {
		t.Fatalf("解码工具结束：%v", err)
	}
	end, ok := rec.Event.(domain.ToolExecutionEnded)
	if !ok {
		t.Fatalf("事件类型 = %T", rec.Event)
	}
	if end.Diff != "-1 old\n+1 new" {
		t.Fatalf("diff = %q", end.Diff)
	}

	messages, err := DecodeMessages(json.RawMessage(
		`{"messages":[{"role":"toolResult","toolCallId":"call_1","toolName":"edit","content":[{"type":"text","text":"完成"}],"details":{"diff":"-2 a\n+2 b"},"isError":false}]}`,
	))
	if err != nil {
		t.Fatalf("解码工具结果消息：%v", err)
	}
	if len(messages) != 1 || messages[0].ToolDiff != "-2 a\n+2 b" {
		t.Fatalf("消息 diff = %+v", messages)
	}
}

func TestDecodeExtensionUI(t *testing.T) {
	records := decodeAll(t, "extension_ui")
	var req domain.ExtensionUIRequested
	for _, rec := range records {
		if ev, ok := rec.Event.(domain.ExtensionUIRequested); ok {
			req = ev
		}
	}
	if req.ID != "ui1" || req.Method != "select" || req.Title != "选择执行范围" {
		t.Fatalf("扩展请求 = %+v", req)
	}
	if len(req.Options) != 3 || req.Options[1] != "本会话" {
		t.Fatalf("扩展选项 = %v", req.Options)
	}
}

func TestDecodeExtensionStatus(t *testing.T) {
	set, err := DecodeLine([]byte(`{"type":"extension_ui_request","id":"s1","method":"setStatus","statusKey":"goal","statusText":"Goal paused: need key"}`))
	if err != nil {
		t.Fatalf("解码 setStatus：%v", err)
	}
	ev, ok := set.Event.(domain.ExtensionUIRequested)
	if !ok || ev.StatusKey != "goal" || ev.StatusText == nil || *ev.StatusText != "Goal paused: need key" {
		t.Fatalf("setStatus 事件 = %+v", set.Event)
	}
	clear, err := DecodeLine([]byte(`{"type":"extension_ui_request","id":"s2","method":"setStatus","statusKey":"goal","statusText":null}`))
	if err != nil {
		t.Fatalf("解码清除：%v", err)
	}
	ev, ok = clear.Event.(domain.ExtensionUIRequested)
	if !ok || ev.StatusText != nil {
		t.Fatalf("清除事件 = %+v", clear.Event)
	}
	notify, err := DecodeLine([]byte(`{"type":"extension_ui_request","id":"n1","method":"notify","message":"目标已暂停","notifyType":"warning"}`))
	if err != nil {
		t.Fatalf("解码 notify：%v", err)
	}
	ev, ok = notify.Event.(domain.ExtensionUIRequested)
	if !ok || ev.Method != "notify" || ev.Message != "目标已暂停" || ev.NotifyType != "warning" {
		t.Fatalf("notify 事件 = %+v", notify.Event)
	}
}

func TestDecodeSubagentEvent(t *testing.T) {
	startLine := `{"type":"extension_ui_request","id":"e1","method":"customEvent","customType":"subagent","payload":{"id":"sub-abc","description":"inspect the auth flow","status":"running","sessionPath":"/tmp/sessions/sub-abc.jsonl","model":{"provider":"anthropic","id":"claude-x","name":"Claude X"}}}`
	rec, err := DecodeLine([]byte(startLine))
	if err != nil {
		t.Fatalf("解码 subagent 开始事件：%v", err)
	}
	if rec.Kind != KindEvent {
		t.Fatalf("类别 = %q，期望 event", rec.Kind)
	}
	got, ok := rec.Event.(domain.SubagentEvent)
	if !ok {
		t.Fatalf("事件类型 = %T", rec.Event)
	}
	want := domain.SubagentEvent{
		ID:          "sub-abc",
		Description: "inspect the auth flow",
		Status:      domain.SubagentRunning,
		SessionPath: "/tmp/sessions/sub-abc.jsonl",
		Model:       &domain.SubagentModel{Provider: "anthropic", ID: "claude-x", Name: "Claude X"},
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("开始事件 = %+v，期望 %+v", got, want)
	}

	// 内部 event 是完整会话事件：message_end 复用同一套解码。
	messageLine := `{"type":"extension_ui_request","id":"e2","method":"customEvent","customType":"subagent","payload":{"id":"sub-abc","status":"running","event":{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"配置在 a.py"}],"stopReason":"stop","timestamp":1764000003200}}}}`
	rec, err = DecodeLine([]byte(messageLine))
	if err != nil {
		t.Fatalf("解码内部消息事件：%v", err)
	}
	got = rec.Event.(domain.SubagentEvent)
	end, ok := got.Event.(domain.MessageEnded)
	if !ok {
		t.Fatalf("内部事件类型 = %T，期望 MessageEnded", got.Event)
	}
	if end.Message.Role != domain.RoleAssistant || end.Message.Text != "配置在 a.py" {
		t.Fatalf("内部消息 = %+v", end.Message)
	}
	if got.Description != "" {
		t.Fatalf("内部事件不应带描述：%+v", got)
	}
	if got.Model != nil {
		t.Fatalf("没有 model 的事件不应带模型：%+v", got.Model)
	}

	// 工具事件同样得到领域事件。
	toolLine := `{"type":"extension_ui_request","id":"e3","method":"customEvent","customType":"subagent","payload":{"id":"sub-abc","status":"running","event":{"type":"tool_execution_start","toolCallId":"call-1","toolName":"bash","args":{"command":"go test ./..."}}}}`
	rec, err = DecodeLine([]byte(toolLine))
	if err != nil {
		t.Fatalf("解码内部工具事件：%v", err)
	}
	got = rec.Event.(domain.SubagentEvent)
	tool, ok := got.Event.(domain.ToolExecutionStarted)
	if !ok {
		t.Fatalf("内部事件类型 = %T，期望 ToolExecutionStarted", got.Event)
	}
	if tool.ToolName != "bash" || tool.Args != "go test ./..." {
		t.Fatalf("内部工具事件 = %+v", tool)
	}

	doneLine := `{"type":"extension_ui_request","id":"e4","method":"customEvent","customType":"subagent","payload":{"id":"sub-abc","status":"completed","sessionPath":"/tmp/sub-abc.jsonl"}}`
	rec, err = DecodeLine([]byte(doneLine))
	if err != nil {
		t.Fatalf("解码 subagent 完成：%v", err)
	}
	got = rec.Event.(domain.SubagentEvent)
	if got.Status != domain.SubagentCompleted || got.SessionPath != "/tmp/sub-abc.jsonl" || got.Event != nil {
		t.Fatalf("完成事件 = %+v", got)
	}

	failedLine := `{"type":"extension_ui_request","id":"e5","method":"customEvent","customType":"subagent","payload":{"id":"sub-abc","status":"failed","error":"子agent执行失败：模型缺失"}}`
	rec, err = DecodeLine([]byte(failedLine))
	if err != nil {
		t.Fatalf("解码 subagent 失败：%v", err)
	}
	got = rec.Event.(domain.SubagentEvent)
	if got.Status != domain.SubagentFailed || got.Error != "子agent执行失败：模型缺失" {
		t.Fatalf("失败事件 = %+v", got)
	}
}

// TestDecodeSubagentPayloadErrors 覆盖非法 payload：缺 id、非法 status、非法内部事件。
func TestDecodeSubagentPayloadErrors(t *testing.T) {
	lines := []string{
		// 缺少 id
		`{"type":"extension_ui_request","id":"e1","method":"customEvent","customType":"subagent","payload":{"status":"running"}}`,
		// status 不在 running/completed/failed 内
		`{"type":"extension_ui_request","id":"e2","method":"customEvent","customType":"subagent","payload":{"id":"sub-1","status":"paused"}}`,
		// 内部 event 不是对象
		`{"type":"extension_ui_request","id":"e3","method":"customEvent","customType":"subagent","payload":{"id":"sub-1","status":"running","event":3}}`,
		// 内部 event 是缺 type 的对象
		`{"type":"extension_ui_request","id":"e4","method":"customEvent","customType":"subagent","payload":{"id":"sub-1","status":"running","event":{}}}`,
		// 内部消息形状不合法
		`{"type":"extension_ui_request","id":"e5","method":"customEvent","customType":"subagent","payload":{"id":"sub-1","status":"running","event":{"type":"message_end","message":"bad"}}}`,
	}
	for _, line := range lines {
		if _, err := DecodeLine([]byte(line)); err == nil {
			t.Fatalf("非法 subagent payload 应报错：%s", line)
		}
	}

	// 内部事件不是会话事件（未知类型）时忽略内部事件，元数据仍然生效。
	line := `{"type":"extension_ui_request","id":"e6","method":"customEvent","customType":"subagent","payload":{"id":"sub-1","status":"running","event":{"type":"future_event","foo":1}}}`
	rec, err := DecodeLine([]byte(line))
	if err != nil {
		t.Fatalf("未知内部事件类型不应报错：%v", err)
	}
	ev, ok := rec.Event.(domain.SubagentEvent)
	if !ok || ev.ID != "sub-1" || ev.Event != nil {
		t.Fatalf("未知内部事件的处理不符：%+v", rec.Event)
	}
}

func TestDecodeErrors(t *testing.T) {
	records := decodeAll(t, "errors")
	if len(records) != 2 {
		t.Fatalf("响应数 = %d，期望 2", len(records))
	}
	if records[0].Response.Success || !strings.Contains(records[0].Response.Error, "Authentication failed") {
		t.Fatalf("第一个响应 = %+v", records[0].Response)
	}
	if records[1].Response.Command != "set_model" || !strings.Contains(records[1].Response.Error, "not found") {
		t.Fatalf("第二个响应 = %+v", records[1].Response)
	}
}

func TestDecodeHelloAndListSessions(t *testing.T) {
	hello := decodeAll(t, "hello")
	if len(hello) != 1 || hello[0].Kind != KindResponse {
		t.Fatalf("hello 记录 = %+v", hello)
	}
	if hello[0].Response.Command != "hello" || len(hello[0].Response.Data) == 0 {
		t.Fatalf("hello 响应 = %+v", hello[0].Response)
	}
	sessions := decodeAll(t, "list_sessions")
	if len(sessions) != 1 || len(sessions[0].Response.Data) == 0 {
		t.Fatalf("list_sessions 响应 = %+v", sessions)
	}
}

// TestHelloCommandsAreKnown 确认 hello 命令表与 requests 表同步：
// 服务端声明的每个命令，桌面端都按请求识别，不会误当成事件。
func TestHelloCommandsAreKnown(t *testing.T) {
	records := decodeAll(t, "hello")
	var data struct {
		Commands []string `json:"commands"`
	}
	if err := json.Unmarshal(records[0].Response.Data, &data); err != nil {
		t.Fatalf("解码 hello 命令表：%v", err)
	}
	if len(data.Commands) == 0 {
		t.Fatal("hello 没有命令表")
	}
	for _, command := range data.Commands {
		if !requests[command] {
			t.Fatalf("requests 表缺少命令 %q", command)
		}
	}
}

func TestDecodeSyntheticEvents(t *testing.T) {
	tests := []struct {
		name string
		line string
		want string
	}{
		{"turn_start", `{"type":"turn_start"}`, "domain.TurnStarted"},
		{"queue_update", `{"type":"queue_update","steering":["停"],"followUp":[]}`, "domain.QueueUpdated"},
		{"compaction_start", `{"type":"compaction_start","reason":"overflow"}`, "domain.CompactionStarted"},
		{"compaction_end", `{"type":"compaction_end","reason":"manual","aborted":false}`, "domain.CompactionEnded"},
		{"auto_retry_start", `{"type":"auto_retry_start","attempt":2,"maxAttempts":3,"delayMs":1000,"errorMessage":"overloaded"}`, "domain.AutoRetryStarted"},
		{"auto_retry_end", `{"type":"auto_retry_end","success":true,"attempt":2}`, "domain.AutoRetryEnded"},
		{"session_info_changed", `{"type":"session_info_changed","name":"新标题"}`, "domain.SessionRenamed"},
		{"session_info_changed null", `{"type":"session_info_changed","name":null}`, "domain.SessionRenamed"},
		{"thinking_level_changed", `{"type":"thinking_level_changed","level":"xhigh"}`, "domain.ThinkingLevelChanged"},
		{"extension_error", `{"type":"extension_error","extensionPath":"/tmp/ext.js","error":"boom"}`, "domain.ExtensionFailed"},
		{"message_update unknown delta", `{"type":"message_update","message":{"role":"assistant","content":[{"type":"text","text":"x"}],"timestamp":1},"assistantMessageEvent":{"type":"future_delta","contentIndex":0}}`, "domain.MessageUpdated"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			rec, err := DecodeLine([]byte(tt.line))
			if err != nil {
				t.Fatalf("解码失败：%v", err)
			}
			if rec.Kind != KindEvent {
				t.Fatalf("类别 = %q，期望 event", rec.Kind)
			}
			if got := eventType(rec.Event); got != tt.want {
				t.Fatalf("事件 = %s，期望 %s", got, tt.want)
			}
		})
	}
}

func TestDecodeUnknownIgnored(t *testing.T) {
	for _, line := range []string{
		`{"type":"future_event","foo":1}`,
		`{"type":"future_request","id":"1"}`,
		// 未知 customType 是扩展广播事件，不是待响应请求。
		`{"type":"extension_ui_request","id":"c1","method":"customEvent","customType":"future","payload":{}}`,
	} {
		rec, err := DecodeLine([]byte(line))
		if err != nil {
			t.Fatalf("未知类型不应报错：%v", err)
		}
		if rec.Kind != KindIgnored || rec.Event != nil {
			t.Fatalf("未知类型结果 = %+v", rec)
		}
	}
}

func TestDecodeMalformed(t *testing.T) {
	if _, err := DecodeLine([]byte(`{"type":`)); err == nil {
		t.Fatal("截断的 JSON 应报错")
	}
	if _, err := DecodeLine([]byte(`{}`)); err == nil {
		t.Fatal("缺少 type 应报错")
	}
}

func TestDecodeRequest(t *testing.T) {
	rec, err := DecodeLine([]byte(`{"type":"set_model","id":"m1","provider":"anthropic","modelId":"claude-sonnet-4-5"}`))
	if err != nil {
		t.Fatalf("解码请求：%v", err)
	}
	if rec.Kind != KindRequest || rec.Request.Provider != "anthropic" || rec.Request.ModelID != "claude-sonnet-4-5" {
		t.Fatalf("请求 = %+v", rec.Request)
	}
}
