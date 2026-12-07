package ui

import (
	"errors"
	"testing"
	"time"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components/sidebar"
)

func TestSendQueuesWhileConnecting(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.attached = true
	c.connecting = true
	a.chats = []*chat{c}
	a.selected = c.id
	a.send(c, "第一条")
	a.send(c, "第二条")
	if c.pendingPrompt != "第一条\n第二条" {
		t.Fatalf("连接中应排队：%q", c.pendingPrompt)
	}
	if c.waiting || len(c.state.Blocks) != 0 {
		t.Fatalf("排队时不应进入生成：waiting=%v blocks=%d", c.waiting, len(c.state.Blocks))
	}
}

func TestStatusConnecting(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.connecting = true
	if got := a.status(c); got != "连接中" {
		t.Fatalf("status = %q", got)
	}
}

func TestSyncTitleFromUser(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "新会话", "~/x", 0, false)
	c.state = domain.Reduce(c.state, domain.MessageStarted{
		Message: domain.Message{Role: domain.RoleUser, Text: "分析依赖图\n补充说明"},
	})
	a.syncTitleFromUser(c)
	if c.displayTitle() != "分析依赖图" {
		t.Fatalf("首条消息标题未同步：%q", c.displayTitle())
	}
	renamed := newChat("s2", "旧标题", "~/x", 0, false)
	renamed.state.Title = "正式名称"
	renamed.state = domain.Reduce(renamed.state, domain.MessageStarted{
		Message: domain.Message{Role: domain.RoleUser, Text: "后续消息"},
	})
	a.syncTitleFromUser(renamed)
	if renamed.displayTitle() != "正式名称" {
		t.Fatalf("已命名标题不应被覆盖：%q", renamed.displayTitle())
	}
}

// TestMergeSubagentHistory 确认附着后拉到的历史子agent 只补缺失 ID，live 状态优先。
func TestMergeSubagentHistory(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, true)
	c.state = domain.Reduce(c.state, domain.SubagentEvent{
		ID: "sub-live", Description: "运行中的任务", Status: domain.SubagentRunning,
		Model: &domain.SubagentModel{Provider: "anthropic", ID: "claude-x", Name: "Claude X"},
		Event: domain.MessageEnded{Message: domain.Message{Role: domain.RoleAssistant, Text: "live 输出"}},
	})
	a.applySubagents(c, []domain.SubagentInfo{
		{ID: "sub-live", Name: "旧描述", Status: domain.SubagentCompleted, SessionPath: "/tmp/live.jsonl",
			ModelProvider: "openai", ModelID: "gpt-old"},
		{ID: "sub-old", Name: "历史任务", Status: domain.SubagentCompleted, SessionPath: "/tmp/old.jsonl",
			ModelProvider: "anthropic", ModelID: "claude-x"},
	})
	if len(c.state.Subagents) != 2 {
		t.Fatalf("子agent 数 = %d，期望 2", len(c.state.Subagents))
	}
	if live := c.state.Subagents[0]; live.Description != "运行中的任务" ||
		live.Status != domain.SubagentRunning || live.ModelID != "claude-x" || live.ModelName != "Claude X" {
		t.Fatalf("历史元数据覆盖了 live 状态：%+v", live)
	}
	if old := c.state.Subagents[1]; old.ID != "sub-old" || old.SessionPath != "/tmp/old.jsonl" ||
		old.ModelProvider != "anthropic" || old.ModelID != "claude-x" {
		t.Fatalf("历史子agent 未合并：%+v", old)
	}
}

// TestOpenSubagentLoadsHistory 确认打开没有转录的历史子agent 时按需拉取消息。
func TestOpenSubagentLoadsHistory(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, true)
	paths := make(chan string, 1)
	c.client = &renameStub{
		childPath: paths,
		childMsgs: []domain.Message{
			{Role: domain.RoleUser, Text: "看看配置"},
			{Role: domain.RoleAssistant, Text: "配置在 a.py"},
		},
	}
	c.state = domain.Reduce(c.state, domain.SubagentsDiscovered{Items: []domain.SubagentInfo{{
		ID: "sub-1", Name: "历史任务", Status: domain.SubagentCompleted, SessionPath: "/tmp/s1/sub-1.jsonl",
	}}})
	a.chats = []*chat{c}
	a.selected = c.id

	a.openSubagent(c, "sub-1")
	if c.subagentOpenID != "sub-1" {
		t.Fatalf("未按 ID 打开详情页：%q", c.subagentOpenID)
	}
	if ui := c.subagentUIFor("sub-1"); !ui.loading {
		t.Fatal("历史子agent 应进入加载中状态")
	}
	select {
	case got := <-paths:
		if got != "/tmp/s1/sub-1.jsonl" {
			t.Fatalf("请求的会话文件不符：%q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("未请求历史子agent 消息")
	}
	// 无窗口时 update 不执行，直接应用结果确认历史落进状态。
	a.applySubagentHistory(c, "sub-1", []domain.Message{
		{Role: domain.RoleUser, Text: "看看配置"},
		{Role: domain.RoleAssistant, Text: "配置在 a.py"},
	}, nil)
	c.subagentUIFor("sub-1").loading = false
	if got := c.state.Subagents[0].State.Blocks; len(got) != 2 || got[1].Text != "配置在 a.py" {
		t.Fatalf("历史转录未还原：%+v", got)
	}
	// 已有转录的子agent 再次打开不再请求。
	a.openSubagent(c, "sub-1")
	select {
	case path := <-paths:
		t.Fatalf("已有转录时不应再次加载：%q", path)
	default:
	}
}

// TestOpenSubagentRunningDoesNotLoad 确认运行中且尚无转录的子agent 不请求历史，先显示等待。
func TestOpenSubagentRunningDoesNotLoad(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, true)
	paths := make(chan string, 1)
	c.client = &renameStub{childPath: paths}
	c.state = domain.Reduce(c.state, domain.SubagentEvent{
		ID: "sub-1", Description: "运行中的任务", Status: domain.SubagentRunning,
		SessionPath: "/tmp/sub-1.jsonl",
	})
	a.chats = []*chat{c}
	a.selected = c.id

	a.openSubagent(c, "sub-1")
	if c.subagentOpenID != "sub-1" {
		t.Fatalf("未按 ID 打开详情页：%q", c.subagentOpenID)
	}
	if ui := c.subagentUIFor("sub-1"); ui.loading {
		t.Fatal("运行中的子agent 不应进入历史加载")
	}
	select {
	case path := <-paths:
		t.Fatalf("运行中的子agent 不应请求历史：%q", path)
	default:
	}
}

// TestOpenSubagentHistoryFailure 确认加载失败记录错误文本。
func TestOpenSubagentHistoryFailure(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, true)
	c.state = domain.Reduce(c.state, domain.SubagentsDiscovered{Items: []domain.SubagentInfo{{
		ID: "sub-1", Name: "历史任务", Status: domain.SubagentCompleted, SessionPath: "/tmp/sub-1.jsonl",
	}}})
	a.applySubagentHistory(c, "sub-1", nil, errors.New("子会话不在父会话目录"))
	if c.state.Subagents[0].Error != "子会话不在父会话目录" {
		t.Fatalf("加载失败未记录：%+v", c.state.Subagents[0])
	}
}

// TestChildInfos 覆盖 attach 后的列表投影：只取父路径一致且 kind 非空的内部子会话，
// 状态与模型一并映射；fork 与其它会话排除。
func TestChildInfos(t *testing.T) {
	entries := []session.Entry{
		{ID: "sub-1", Path: "/tmp/s1/sub-1.jsonl", Title: "内部任务",
			ParentSessionPath: "/tmp/s1.jsonl", ParentSessionKind: "subagent",
			Status: "completed", ModelProvider: "anthropic", ModelID: "claude-x"},
		{ID: "child-2", Path: "/tmp/s1/c2.jsonl", Title: "插件任务",
			ParentSessionPath: "/tmp/s1.jsonl", ParentSessionKind: "plugin-y",
			Status: "failed"},
		{ID: "fork-1", Path: "/tmp/f1.jsonl", Title: "分叉会话",
			ParentSessionPath: "/tmp/s1.jsonl", Status: "completed"},
		{ID: "other", Path: "/tmp/o.jsonl", Title: "别家子会话",
			ParentSessionPath: "/tmp/other.jsonl", ParentSessionKind: "subagent"},
		{ID: "main", Path: "/tmp/m.jsonl", Title: "主会话"},
	}
	infos := childInfos(entries, "/tmp/s1.jsonl")
	if len(infos) != 2 {
		t.Fatalf("内部子会话数 = %d，期望 2：%+v", len(infos), infos)
	}
	first := infos[0]
	if first.ID != "sub-1" || first.SessionPath != "/tmp/s1/sub-1.jsonl" ||
		first.Name != "内部任务" || first.Status != domain.SubagentCompleted ||
		first.ModelProvider != "anthropic" || first.ModelID != "claude-x" {
		t.Fatalf("首条投影不符：%+v", first)
	}
	if infos[1].ID != "child-2" || infos[1].Status != domain.SubagentFailed {
		t.Fatalf("失败状态未映射：%+v", infos[1])
	}
	if got := childInfos(entries, ""); len(got) != 0 {
		t.Fatalf("没有父会话文件时不应投影子会话：%+v", got)
	}
}
