package rpcclient

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"math"
	"os"
	"reflect"
	"strings"
	"testing"
	"time"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
)

// TestHelperProcess 扮演 seed RPC 服务端；仅在 GO_WANT_RPC_HELPER=1 时运行。
func TestHelperProcess(t *testing.T) {
	if os.Getenv("GO_WANT_RPC_HELPER_EXIT") == "1" {
		fmt.Fprintln(os.Stderr, "启动失败：配置缺失")
		time.Sleep(150 * time.Millisecond)
		os.Exit(2)
	}
	if os.Getenv("GO_WANT_RPC_HELPER") != "1" {
		return
	}
	in := bufio.NewScanner(os.Stdin)
	out := bufio.NewWriter(os.Stdout)
	enc := json.NewEncoder(out)
	write := func(value any) {
		_ = enc.Encode(value)
		_ = out.Flush()
	}
	type response struct {
		ID      string `json:"id"`
		Type    string `json:"type"`
		Command string `json:"command"`
		Success bool   `json:"success"`
		Data    any    `json:"data,omitempty"`
		Error   string `json:"error,omitempty"`
	}
	catalogData := func() map[string]any {
		return map[string]any{
			"models": []any{
				map[string]any{
					"provider": "openai", "providerName": "OpenAI", "id": "gpt-x", "name": "GPT X",
					"api": "openai-responses", "builtIn": true, "configured": true,
					"reasoning": true, "input": []string{"text", "image"},
					"contextWindow": 400000, "maxTokens": 128000,
				},
				map[string]any{
					"provider": "anthropic", "providerName": "Anthropic", "id": "claude-x", "name": "Claude X",
					"api": "anthropic-messages", "builtIn": true, "configured": false,
					"reasoning": true, "contextWindow": 200000, "maxTokens": 64000,
				},
			},
			"providers": []any{
				map[string]any{"id": "openai", "name": "OpenAI", "builtIn": true, "configured": true, "source": "oauth", "label": "ChatGPT"},
				map[string]any{"id": "anthropic", "name": "Anthropic", "builtIn": true, "configured": false},
			},
			"custom": []any{
				map[string]any{
					"id": "custom-x", "name": "Custom X", "baseUrl": "https://custom.example/v1",
					"api": "openai-completions", "builtIn": false, "hasApiKey": true,
					"models": []any{
						map[string]any{"id": "model-y", "name": "Model Y", "contextWindow": 128000, "maxTokens": 8192, "reasoning": true},
					},
				},
			},
		}
	}
	for in.Scan() {
		var command struct {
			ID          string          `json:"id"`
			Type        string          `json:"type"`
			Message     string          `json:"message"`
			SessionPath string          `json:"sessionPath"`
			Provider    json.RawMessage `json:"provider"`
			ModelID     string          `json:"modelId"`
			ModelArg    *struct {
				ID            string `json:"id"`
				Name          string `json:"name"`
				ContextWindow int    `json:"contextWindow"`
				MaxTokens     int    `json:"maxTokens"`
				Reasoning     bool   `json:"reasoning"`
			} `json:"model"`
			Images []struct {
				Type     string `json:"type"`
				Data     string `json:"data"`
				MimeType string `json:"mimeType"`
			} `json:"images"`
		}
		if err := json.Unmarshal(in.Bytes(), &command); err != nil {
			continue
		}
		switch command.Type {
		case "hello":
			write(response{ID: command.ID, Type: "response", Command: "hello", Success: true,
				Data: map[string]any{"protocolVersion": 1}})
		case "get_state":
			write(response{ID: command.ID, Type: "response", Command: "get_state", Success: true,
				Data: map[string]any{
					"model": map[string]any{
						"provider": "anthropic", "id": "claude-test", "name": "Claude Test",
					},
					"thinkingLevel": "medium",
					"sessionId":     "s1",
					"sessionFile":   "/tmp/s1.jsonl",
					"sessionName":   "测试会话",
				}})
		case "get_available_models":
			write(response{ID: command.ID, Type: "response", Command: "get_available_models", Success: true,
				Data: map[string]any{"models": []any{
					map[string]any{"provider": "anthropic", "id": "claude-test", "name": "Claude Test", "type": "chat"},
					map[string]any{"provider": "openai", "id": "gpt-test", "name": "GPT Test"},
					map[string]any{"provider": "openai", "id": "image-test", "name": "Image", "type": "image"},
				}}})
		case "get_session_stats":
			write(response{ID: command.ID, Type: "response", Command: "get_session_stats", Success: true,
				Data: map[string]any{"contextUsage": map[string]any{
					"tokens": 148000, "contextWindow": 200000, "percent": 74.2,
				}}})
		case "get_messages":
			write(response{ID: command.ID, Type: "response", Command: "get_messages", Success: true,
				Data: map[string]any{"messages": []any{
					map[string]any{"role": "user", "content": "你好"},
					map[string]any{"role": "assistant", "content": []any{
						map[string]any{"type": "text", "text": "收到"},
					}},
				}}})
		case "prompt":
			if command.Message == "图片" {
				if len(command.Images) != 1 || command.Images[0].Type != "image" ||
					command.Images[0].MimeType != "image/png" || command.Images[0].Data == "" {
					write(response{ID: command.ID, Type: "response", Command: "prompt",
						Success: false, Error: "图片内容缺失"})
					continue
				}
				write(response{ID: command.ID, Type: "response", Command: "prompt", Success: true})
				continue
			}
			if command.Message == "flood" {
				for i := 0; i < 5000; i++ {
					write(map[string]any{
						"type":    "message_update",
						"message": map[string]any{"role": "assistant", "content": []any{}},
						"assistantMessageEvent": map[string]any{
							"type": "text_delta", "contentIndex": 0, "delta": "x",
						},
					})
				}
				write(response{ID: command.ID, Type: "response", Command: "prompt", Success: true})
				continue
			}
			if command.Message == "失败" {
				write(response{ID: command.ID, Type: "response", Command: "prompt",
					Success: false, Error: "模型不可用"})
				continue
			}
			write(map[string]any{"type": "agent_start"})
			write(map[string]any{"type": "message_start", "message": map[string]any{
				"role": "user", "content": command.Message,
			}})
			write(map[string]any{"type": "message_start", "message": map[string]any{
				"role": "assistant", "content": []any{},
			}})
			write(map[string]any{
				"type":    "message_update",
				"message": map[string]any{"role": "assistant", "content": []any{}},
				"assistantMessageEvent": map[string]any{
					"type": "text_delta", "contentIndex": 0, "delta": "回复",
				},
			})
			write(map[string]any{"type": "message_end", "message": map[string]any{
				"role": "assistant", "stopReason": "stop",
				"content": []any{map[string]any{"type": "text", "text": "回复"}},
			}})
			write(map[string]any{"type": "agent_end", "messages": []any{
				map[string]any{"role": "user", "content": command.Message},
				map[string]any{"role": "assistant", "content": []any{
					map[string]any{"type": "text", "text": "回复"},
				}},
			}})
			write(response{ID: command.ID, Type: "response", Command: "prompt", Success: true})
		case "steer":
			if command.Message == "图片" {
				if len(command.Images) != 1 || command.Images[0].Type != "image" ||
					command.Images[0].MimeType != "image/png" || command.Images[0].Data == "" {
					write(response{ID: command.ID, Type: "response", Command: command.Type,
						Success: false, Error: "图片内容缺失"})
					continue
				}
			}
			write(response{ID: command.ID, Type: "response", Command: command.Type, Success: true})
		case "set_model", "abort", "set_session_name", "set_thinking_level", "compact", "fork", "clone":
			write(response{ID: command.ID, Type: "response", Command: command.Type, Success: true})
		case "list_sessions":
			write(response{ID: command.ID, Type: "response", Command: "list_sessions", Success: true,
				Data: map[string]any{"sessions": []any{
					map[string]any{
						"path": "/tmp/a.jsonl", "id": "a", "cwd": "/tmp",
						"created": "2026-11-24T10:00:00Z", "modified": "2026-11-24T11:00:00Z",
						"messageCount": 2, "name": "命名会话", "status": "completed",
						"model": map[string]any{"provider": "anthropic", "id": "claude-x"},
					},
					map[string]any{
						"path": "/tmp/b.jsonl", "id": "b", "cwd": "/tmp",
						"created": "2026-11-23T10:00:00Z", "modified": "2026-11-23T11:00:00Z",
						"messageCount": 0, "firstMessage": "你好", "status": "failed",
					},
					map[string]any{
						"path": "/tmp/sub.jsonl", "id": "sub", "cwd": "/tmp",
						"created": "2026-11-22T10:00:00Z", "modified": "2026-11-22T11:00:00Z",
						"messageCount": 1, "name": "子会话", "parentSessionPath": "/tmp/a.jsonl",
						"parentSessionKind": "subagent", "status": "completed",
						"model": map[string]any{"provider": "openai", "id": "gpt-x"},
					},
					map[string]any{
						"path": "/tmp/fork.jsonl", "id": "fork", "cwd": "/tmp",
						"created": "2026-11-21T10:00:00Z", "modified": "2026-11-21T11:00:00Z",
						"messageCount": 2, "name": "分叉分支", "parentSessionPath": "/tmp/a.jsonl",
						"status": "completed",
					},
				}}})

		case "get_session_messages":
			if command.SessionPath == "" {
				write(response{ID: command.ID, Type: "response", Command: command.Type,
					Success: false, Error: "缺少 sessionPath"})
				continue
			}
			write(response{ID: command.ID, Type: "response", Command: command.Type, Success: true,
				Data: map[string]any{
					"name": "inspect the auth flow",
					"messages": []any{
						map[string]any{"role": "user", "content": "看看登录入口"},
						map[string]any{"role": "assistant", "content": []any{
							map[string]any{"type": "text", "text": "登录入口在 auth.py"},
						}},
					},
				}})
		case "get_fork_messages":
			write(response{ID: command.ID, Type: "response", Command: "get_fork_messages", Success: true,
				Data: map[string]any{"messages": []any{
					map[string]any{"entryId": "u1", "text": "第一问"},
					map[string]any{"entryId": "u2", "text": "第二问"},
				}}})
		case "get_model_catalog":
			write(response{ID: command.ID, Type: "response", Command: command.Type, Success: true,
				Data: catalogData()})
		case "save_custom_model":
			var provider *struct {
				ID      string `json:"id"`
				Name    string `json:"name"`
				BaseURL string `json:"baseUrl"`
				API     string `json:"api"`
				APIKey  string `json:"apiKey"`
			}
			if len(command.Provider) > 0 {
				var parsed struct {
					ID      string `json:"id"`
					Name    string `json:"name"`
					BaseURL string `json:"baseUrl"`
					API     string `json:"api"`
					APIKey  string `json:"apiKey"`
				}
				if json.Unmarshal(command.Provider, &parsed) == nil {
					provider = &parsed
				}
			}
			model := command.ModelArg
			if provider == nil || model == nil ||
				provider.ID != "custom-x" || provider.Name != "Custom X" ||
				provider.BaseURL != "https://custom.example/v1" ||
				provider.API != "openai-completions" || provider.APIKey != "sk-test" ||
				model.ID != "model-y" || model.Name != "Model Y" ||
				model.ContextWindow != 128000 || model.MaxTokens != 8192 || !model.Reasoning {
				write(response{ID: command.ID, Type: "response", Command: command.Type,
					Success: false, Error: "保存请求格式不符"})
				continue
			}
			if provider.ID == "fail-provider" {
				write(response{ID: command.ID, Type: "response", Command: command.Type,
					Success: false, Error: "写入 models.json 失败"})
				continue
			}
			write(response{ID: command.ID, Type: "response", Command: command.Type, Success: true,
				Data: map[string]any{"catalog": catalogData()}})
		case "delete_custom_provider":
			var providerID string
			_ = json.Unmarshal(command.Provider, &providerID)
			if providerID == "missing" {
				write(response{ID: command.ID, Type: "response", Command: command.Type,
					Success: false, Error: "供应商不存在"})
				continue
			}
			if providerID != "custom-x" {
				write(response{ID: command.ID, Type: "response", Command: command.Type,
					Success: false, Error: "删除请求格式不符"})
				continue
			}
			write(response{ID: command.ID, Type: "response", Command: command.Type, Success: true,
				Data: map[string]any{"catalog": catalogData()}})
		case "test_model":
			var providerID string
			_ = json.Unmarshal(command.Provider, &providerID)
			if providerID != "custom-x" {
				write(response{ID: command.ID, Type: "response", Command: command.Type,
					Success: false, Error: "测试请求格式不符"})
				continue
			}
			switch command.ModelID {
			case "model-y":
				write(response{ID: command.ID, Type: "response", Command: command.Type, Success: true,
					Data: map[string]any{"ok": true, "message": "连接成功", "latencyMs": 123, "text": "pong"}})
			case "fail-model":
				write(response{ID: command.ID, Type: "response", Command: command.Type, Success: true,
					Data: map[string]any{"ok": false, "error": "连接失败：凭据无效", "latencyMs": 42}})
			default:
				write(response{ID: command.ID, Type: "response", Command: command.Type,
					Success: false, Error: "模型不存在"})
			}
		case "get_commands":
			write(response{ID: command.ID, Type: "response", Command: "get_commands", Success: true,
				Data: map[string]any{"commands": []any{
					map[string]any{"name": "review", "description": "审查改动", "source": "extension",
						"sourceInfo": map[string]any{"path": "/tmp/skills/pdf/SKILL.md"}},
					map[string]any{"name": "summarize", "description": "总结对话", "source": "prompt"},
				}}})
		case "list_plugins":
			write(response{ID: command.ID, Type: "response", Command: "list_plugins", Success: true,
				Data: map[string]any{
					"skills": []any{
						map[string]any{"name": "pdf", "description": "处理 PDF", "path": "/tmp/pdf/SKILL.md", "scope": "global", "source": "auto", "enabled": true, "removable": true},
					},
					"extensions": []any{
						map[string]any{"name": "trace", "path": "/tmp/extensions/trace.py", "scope": "project", "source": "auto", "enabled": false, "removable": true},
					},
				}})
		}
	}
	os.Exit(0)
}

func helperOptions(t *testing.T) Options {
	t.Helper()
	return Options{
		Command: []string{os.Args[0], "-test.run=TestHelperProcess", "--"},
		Dir:     t.TempDir(),
		Env:     []string{"GO_WANT_RPC_HELPER=1"},
	}
}

func startClient(t *testing.T) *Client {
	t.Helper()
	client, err := New(helperOptions(t))
	if err != nil {
		t.Fatalf("启动客户端：%v", err)
	}
	t.Cleanup(func() { _ = client.Close() })
	return client
}

func TestAttachReturnsSnapshot(t *testing.T) {
	client := startClient(t)
	snap, err := client.Attach(context.Background())
	if err != nil {
		t.Fatalf("Attach：%v", err)
	}
	if snap.Meta.SessionID != "s1" || snap.Meta.Title != "测试会话" {
		t.Fatalf("元信息不符：%+v", snap.Meta)
	}
	if snap.Meta.SessionPath != "/tmp/s1.jsonl" {
		t.Fatalf("会话路径不符：%q", snap.Meta.SessionPath)
	}
	if snap.Meta.Provider != "anthropic" || snap.Meta.Model != "claude-test" || snap.Meta.ThinkingLevel != "medium" {
		t.Fatalf("模型信息不符：%+v", snap.Meta)
	}
	if snap.Meta.ModelName != "Claude Test" {
		t.Fatalf("模型名称不符：%q", snap.Meta.ModelName)
	}
	if len(snap.Models) != 2 || snap.Models[0].Name != "Claude Test" || snap.Models[1].ID != "gpt-test" {
		t.Fatalf("可用模型不符：%+v", snap.Models)
	}
	if snap.Meta.Workspace == "" {
		t.Fatal("工作区应为子进程目录")
	}
	if len(snap.Messages) != 2 || snap.Messages[0].Text != "你好" || snap.Messages[1].Text != "收到" {
		t.Fatalf("历史消息不符：%+v", snap.Messages)
	}
}

func TestStats(t *testing.T) {
	client := startClient(t)
	usage, err := client.Stats(context.Background())
	if err != nil {
		t.Fatalf("Stats：%v", err)
	}
	if usage.Tokens == nil || *usage.Tokens != 148000 {
		t.Fatalf("上下文 tokens 不符：%+v", usage)
	}
	if usage.Window != 200000 {
		t.Fatalf("上下文窗口不符：%+v", usage)
	}
	if usage.Percent == nil || math.Abs(*usage.Percent-74.2) > 1e-9 {
		t.Fatalf("上下文百分比不符：%+v", usage)
	}
}

func TestPromptWithImages(t *testing.T) {
	client := startClient(t)
	err := client.Prompt(context.Background(), session.Prompt{
		Text:   "图片",
		Images: []session.Image{{Data: []byte("png"), MimeType: "image/png"}},
	})
	if err != nil {
		t.Fatalf("Prompt 图片：%v", err)
	}
}

func TestSteerWithImages(t *testing.T) {
	client := startClient(t)
	err := client.Steer(context.Background(), session.Prompt{
		Text:   "图片",
		Images: []session.Image{{Data: []byte("png"), MimeType: "image/png"}},
	})
	if err != nil {
		t.Fatalf("Steer 图片：%v", err)
	}
}

func TestPromptStreamsEvents(t *testing.T) {
	client := startClient(t)
	if _, err := client.Attach(context.Background()); err != nil {
		t.Fatalf("Attach：%v", err)
	}
	if err := client.Prompt(context.Background(), session.Prompt{Text: "检查"}); err != nil {
		t.Fatalf("Prompt：%v", err)
	}
	deadline := time.After(3 * time.Second)
	for {
		select {
		case ev := <-client.Events():
			switch e := ev.(type) {
			case domain.MessageStarted:
				if e.Message.Role == domain.RoleUser && e.Message.Text != "检查" {
					t.Fatalf("用户消息不符：%q", e.Message.Text)
				}
			case domain.AgentEnded:
				if len(e.Messages) < 2 || e.Messages[0].Text != "检查" {
					t.Fatalf("结束消息不符：%+v", e.Messages)
				}
				return
			}
		case <-deadline:
			t.Fatal("等待事件超时")
		}
	}
}

func TestPromptErrorIncludesServerMessage(t *testing.T) {
	client := startClient(t)
	if _, err := client.Attach(context.Background()); err != nil {
		t.Fatalf("Attach：%v", err)
	}
	err := client.Prompt(context.Background(), session.Prompt{Text: "失败"})
	if err == nil || !strings.Contains(err.Error(), "模型不可用") {
		t.Fatalf("错误未透传：%v", err)
	}
}

func TestRequestsProgressWithoutEventConsumer(t *testing.T) {
	client := startClient(t)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := client.Prompt(ctx, session.Prompt{Text: "flood"}); err != nil {
		t.Fatalf("大量事件时 Prompt 应返回：%v", err)
	}
	if err := client.Rename(ctx, "仍可响应"); err != nil {
		t.Fatalf("事件未消费时请求仍应成功：%v", err)
	}
}

func TestSetModelAndAbort(t *testing.T) {
	client := startClient(t)
	if _, err := client.Attach(context.Background()); err != nil {
		t.Fatalf("Attach：%v", err)
	}
	if err := client.SetModel(context.Background(), "anthropic", "claude-test"); err != nil {
		t.Fatalf("SetModel：%v", err)
	}
	if err := client.Abort(context.Background()); err != nil {
		t.Fatalf("Abort：%v", err)
	}
	if err := client.Rename(context.Background(), "新标题"); err != nil {
		t.Fatalf("Rename：%v", err)
	}
	if err := client.SetThinking(context.Background(), "high"); err != nil {
		t.Fatalf("SetThinking：%v", err)
	}
}

func TestCloseClosesEvents(t *testing.T) {
	client := startClient(t)
	if _, err := client.Attach(context.Background()); err != nil {
		t.Fatalf("Attach：%v", err)
	}
	if err := client.Close(); err != nil {
		t.Fatalf("Close：%v", err)
	}
	done := make(chan struct{})
	go func() {
		for range client.Events() {
		}
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(3 * time.Second):
		t.Fatal("Close 后事件通道未关闭")
	}
}

func TestDisplayTitle(t *testing.T) {
	if got := (SessionEntry{FirstMessage: "(no messages)"}).DisplayTitle(); got != "未命名会话" {
		t.Fatalf("空会话标题 = %q", got)
	}
	if got := (SessionEntry{FirstMessage: "你好\n第二行"}).DisplayTitle(); got != "你好" {
		t.Fatalf("首条消息标题 = %q", got)
	}
	if got := (SessionEntry{Name: "命名", FirstMessage: "你好"}).DisplayTitle(); got != "命名" {
		t.Fatalf("名称应优先 = %q", got)
	}
}

func TestBuildArgs(t *testing.T) {
	got := buildArgs(Options{
		Command:     []string{"seed"},
		ExtraArgs:   []string{"--no-session"},
		SessionPath: "/tmp/s.jsonl",
		Launch:      session.Launch{Provider: "p", Model: "m"},
	})
	want := []string{
		"--no-session", "--mode", "rpc",
		"--provider", "p", "--model", "m",
		"--session", "/tmp/s.jsonl",
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("启动参数不符：%v", got)
	}
}

func TestCompact(t *testing.T) {
	client := startClient(t)
	if err := client.Compact(context.Background(), "保留测试"); err != nil {
		t.Fatalf("Compact：%v", err)
	}
}

func TestForkMessages(t *testing.T) {
	client := startClient(t)
	messages, err := client.ForkMessages(context.Background())
	if err != nil {
		t.Fatalf("ForkMessages：%v", err)
	}
	if len(messages) != 2 || messages[1].EntryID != "u2" || messages[1].Text != "第二问" {
		t.Fatalf("分叉消息不符：%+v", messages)
	}
}

func TestForkAndClone(t *testing.T) {
	client := startClient(t)
	if err := client.Fork(context.Background(), "u2"); err != nil {
		t.Fatalf("Fork：%v", err)
	}
	if err := client.Clone(context.Background()); err != nil {
		t.Fatalf("Clone：%v", err)
	}
}

func TestCommands(t *testing.T) {
	client := startClient(t)
	commands, err := client.Commands(context.Background())
	if err != nil {
		t.Fatalf("Commands：%v", err)
	}
	if len(commands) != 2 || commands[0].Name != "review" ||
		commands[0].Description != "审查改动" || commands[1].Source != "prompt" {
		t.Fatalf("命令列表不符：%+v", commands)
	}
	if commands[0].SourcePath != "/tmp/skills/pdf/SKILL.md" {
		t.Fatalf("命令来源路径不符：%+v", commands[0])
	}
	if commands[1].SourcePath != "" {
		t.Fatalf("缺 sourceInfo 时应留空：%+v", commands[1])
	}
}

func TestPlugins(t *testing.T) {
	client := startClient(t)
	list, err := client.Plugins(context.Background())
	if err != nil {
		t.Fatalf("Plugins：%v", err)
	}
	if len(list.Skills) != 1 || list.Skills[0].Name != "pdf" || !list.Skills[0].Enabled {
		t.Fatalf("技能清单不符：%+v", list.Skills)
	}
	if len(list.Extensions) != 1 || list.Extensions[0].Name != "trace" || list.Extensions[0].Enabled {
		t.Fatalf("扩展清单不符：%+v", list.Extensions)
	}
}

func TestListSessions(t *testing.T) {
	entries, err := ListSessions(context.Background(), helperOptions(t))
	if err != nil {
		t.Fatalf("ListSessions：%v", err)
	}
	if len(entries) != 4 {
		t.Fatalf("会话数量不符：%d", len(entries))
	}
	if entries[0].Name != "命名会话" || entries[0].MessageCount != 2 {
		t.Fatalf("首条元数据不符：%+v", entries[0])
	}
	if entries[1].FirstMessage != "你好" {
		t.Fatalf("首条消息不符：%+v", entries[1])
	}
	if entries[0].Modified.IsZero() {
		t.Fatal("修改时间未解析")
	}
	if entries[0].ParentSessionPath != "" || entries[2].ParentSessionPath != "/tmp/a.jsonl" {
		t.Fatalf("父会话路径未解析：%+v", entries)
	}
	if entries[2].ParentSessionKind != "subagent" || entries[0].ParentSessionKind != "" {
		t.Fatalf("父会话类型未解析：%+v", entries)
	}
	if entries[0].Status != "completed" || entries[1].Status != "failed" {
		t.Fatalf("会话状态未解析：%+v", entries)
	}
	if entries[0].Model == nil || entries[0].Model.Provider != "anthropic" ||
		entries[0].Model.ID != "claude-x" {
		t.Fatalf("会话模型未解析：%+v", entries[0])
	}
	if entries[1].Model != nil {
		t.Fatalf("没有 model 的条目不应带模型：%+v", entries[1])
	}
	if entries[3].ParentSessionKind != "" {
		t.Fatalf("fork 分支不应带 kind：%+v", entries[3])
	}
}

func TestClientListSessions(t *testing.T) {
	client := startClient(t)
	entries, err := client.ListSessions(context.Background())
	if err != nil {
		t.Fatalf("ListSessions：%v", err)
	}
	if len(entries) != 4 {
		t.Fatalf("会话数量不符：%d", len(entries))
	}
	first := entries[0]
	if first.ID != "a" || first.Title != "命名会话" || first.Status != "completed" {
		t.Fatalf("首条会话不符：%+v", first)
	}
	if first.ModelProvider != "anthropic" || first.ModelID != "claude-x" {
		t.Fatalf("模型未映射：%+v", first)
	}
	if entries[1].Title != "你好" || entries[1].Status != "failed" || entries[1].ModelID != "" {
		t.Fatalf("首条消息标题或状态不符：%+v", entries[1])
	}
	child := entries[2]
	if child.ParentSessionPath != "/tmp/a.jsonl" || child.ParentSessionKind != "subagent" ||
		child.ModelProvider != "openai" || child.ModelID != "gpt-x" {
		t.Fatalf("子会话条目不符：%+v", child)
	}
	if entries[3].ParentSessionKind != "" {
		t.Fatalf("fork 分支不应带 kind：%+v", entries[3])
	}
}

func TestSessionMessages(t *testing.T) {
	client := startClient(t)
	messages, err := client.SessionMessages(context.Background(), "/tmp/s1/sub-1.jsonl")
	if err != nil {
		t.Fatalf("SessionMessages：%v", err)
	}
	if len(messages) != 2 || messages[0].Text != "看看登录入口" ||
		messages[1].Text != "登录入口在 auth.py" {
		t.Fatalf("子会话消息不符：%+v", messages)
	}
	if messages[1].Role != domain.RoleAssistant {
		t.Fatalf("角色不符：%+v", messages[1])
	}
}

func TestExitErrorIncludesStderr(t *testing.T) {
	client, err := New(Options{
		Command: []string{os.Args[0], "-test.run=TestHelperProcess", "--"},
		Dir:     t.TempDir(),
		Env:     []string{"GO_WANT_RPC_HELPER_EXIT=1"},
	})
	if err != nil {
		t.Fatalf("启动客户端：%v", err)
	}
	defer func() { _ = client.Close() }()
	_, attachErr := client.Attach(context.Background())
	if attachErr == nil {
		t.Fatal("进程退出时 Attach 应失败")
	}
	if !strings.Contains(attachErr.Error(), "seed 进程已退出") ||
		!strings.Contains(attachErr.Error(), "启动失败：配置缺失") {
		t.Fatalf("退出错误未包含 stderr：%v", attachErr)
	}
}

func TestModelCatalogCommands(t *testing.T) {
	client := startClient(t)
	catalog, err := client.GetModelCatalog(context.Background())
	if err != nil {
		t.Fatalf("GetModelCatalog：%v", err)
	}
	if len(catalog.Models) != 2 || len(catalog.Providers) != 2 || len(catalog.Custom) != 1 {
		t.Fatalf("模型目录数量不符：%+v", catalog)
	}
	model := catalog.Models[0]
	if model.Provider != "openai" || model.ProviderName != "OpenAI" || model.ID != "gpt-x" ||
		model.Name != "GPT X" || model.API != "openai-responses" || !model.BuiltIn ||
		!model.Configured || !model.Reasoning || model.ContextWindow != 400000 || model.MaxTokens != 128000 {
		t.Fatalf("模型字段未解码：%+v", model)
	}
	if len(model.Input) != 2 || model.Input[1] != "image" {
		t.Fatalf("模型输入类型未解码：%+v", model.Input)
	}
	provider := catalog.Providers[0]
	if provider.ID != "openai" || provider.Label != "ChatGPT" || !provider.Configured ||
		provider.Source != "oauth" {
		t.Fatalf("供应商字段未解码：%+v", provider)
	}
	custom := catalog.Custom[0]
	if custom.ID != "custom-x" || custom.BaseURL != "https://custom.example/v1" ||
		custom.API != "openai-completions" || !custom.HasAPIKey || len(custom.Models) != 1 {
		t.Fatalf("自定义供应商未解码：%+v", custom)
	}
	customModel := custom.Models[0]
	if customModel.ID != "model-y" || customModel.ContextWindow != 128000 ||
		customModel.MaxTokens != 8192 || !customModel.Reasoning {
		t.Fatalf("自定义模型未解码：%+v", customModel)
	}
}

func TestSaveCustomModelCommand(t *testing.T) {
	client := startClient(t)
	catalog, err := client.SaveCustomModel(context.Background(), session.CustomProviderInput{
		ID:      "custom-x",
		Name:    "Custom X",
		BaseURL: "https://custom.example/v1",
		API:     "openai-completions",
		APIKey:  "sk-test",
		Models: []session.CustomModelInfo{{
			ID: "model-y", Name: "Model Y", ContextWindow: 128000, MaxTokens: 8192, Reasoning: true,
		}},
	})
	if err != nil {
		t.Fatalf("SaveCustomModel：%v", err)
	}
	if len(catalog.Custom) != 1 || catalog.Custom[0].ID != "custom-x" {
		t.Fatalf("保存返回目录不符：%+v", catalog.Custom)
	}
}

func TestDeleteCustomProviderCommand(t *testing.T) {
	client := startClient(t)
	catalog, err := client.DeleteCustomProvider(context.Background(), "custom-x")
	if err != nil {
		t.Fatalf("DeleteCustomProvider：%v", err)
	}
	if len(catalog.Custom) != 1 || catalog.Custom[0].ID != "custom-x" {
		t.Fatalf("删除返回目录不符：%+v", catalog.Custom)
	}
}

func TestTestModelCommand(t *testing.T) {
	client := startClient(t)
	result, err := client.TestModel(context.Background(), "custom-x", "model-y")
	if err != nil {
		t.Fatalf("TestModel：%v", err)
	}
	if !result.OK || result.Message != "连接成功" || result.Text != "pong" || result.LatencyMS != 123 {
		t.Fatalf("测试结果未解码：%+v", result)
	}
	failed, err := client.TestModel(context.Background(), "custom-x", "fail-model")
	if err != nil {
		t.Fatalf("TestModel 失败结果：%v", err)
	}
	if failed.OK || failed.Error != "连接失败：凭据无效" || failed.LatencyMS != 42 {
		t.Fatalf("失败结果未解码：%+v", failed)
	}
}

func TestModelCatalogErrors(t *testing.T) {
	client := startClient(t)
	if _, err := client.DeleteCustomProvider(context.Background(), "missing"); err == nil ||
		!strings.Contains(err.Error(), "供应商不存在") {
		t.Fatalf("删除错误未透传：%v", err)
	}
	if _, err := client.TestModel(context.Background(), "custom-x", "rpc-error"); err == nil ||
		!strings.Contains(err.Error(), "模型不存在") {
		t.Fatalf("测试错误未透传：%v", err)
	}
}
