package ui

import (
	"testing"
	"time"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components/sidebar"
)

func branchBlocks() []domain.Block {
	return []domain.Block{
		{ID: "u1", Kind: domain.BlockUser, Text: "第一问"},
		{ID: "a1", Kind: domain.BlockAssistant, Text: "第一答"},
		{ID: "u2", Kind: domain.BlockUser, Text: "第二问"},
		{ID: "a2", Kind: domain.BlockAssistant, Text: "第二答"},
	}
}

func TestBranchPlanFor(t *testing.T) {
	plan, ok := branchPlanFor(branchBlocks(), "a1")
	if !ok || plan.next != "u2" || len(plan.users) != 2 {
		t.Fatalf("第一条回复应分叉到下一条用户消息前：%+v ok=%v", plan, ok)
	}
	plan, ok = branchPlanFor(branchBlocks(), "a2")
	if !ok || plan.next != "" {
		t.Fatalf("最后一条回复应使用当前叶节点：%+v ok=%v", plan, ok)
	}
	if _, ok := branchPlanFor(branchBlocks(), "u2"); ok {
		t.Fatal("非助手块不应可分叉")
	}
}

func TestMatchForkEntry(t *testing.T) {
	users := []userRef{
		{id: "u1", text: "第一问"},
		{id: "u2", text: "第二问"},
		{id: "u3", text: "第二问"},
	}
	messages := []session.ForkMessage{
		{EntryID: "e1", Text: "第一问"},
		{EntryID: "e2", Text: "第二问"},
		{EntryID: "e3", Text: "第二问"},
	}
	if entry, ok := matchForkEntry(messages, users, "u2"); !ok || entry != "e2" {
		t.Fatalf("重复文本应从后向前对齐：%q ok=%v", entry, ok)
	}
	if entry, ok := matchForkEntry(messages, users, "u3"); !ok || entry != "e3" {
		t.Fatalf("最后一条应映射到最后一项：%q ok=%v", entry, ok)
	}
	// 压缩后转录只保留最近消息：仍应从后向前对齐。
	compactedUsers := []userRef{{id: "u3", text: "第二问"}}
	if entry, ok := matchForkEntry(messages, compactedUsers, "u3"); !ok || entry != "e3" {
		t.Fatalf("压缩后应从后向前对齐：%q ok=%v", entry, ok)
	}
	if _, ok := matchForkEntry(messages, []userRef{{id: "u4", text: "不存在"}}, "u4"); ok {
		t.Fatal("不存在的消息不应映射")
	}
}

func TestForkReplyUsesNextUserMessage(t *testing.T) {
	a, c := newCommandChat()
	c.state.Blocks = branchBlocks()
	stub := &renameStub{
		forked:       make(chan string, 1),
		forkMessages: []session.ForkMessage{{EntryID: "e1", Text: "第一问"}, {EntryID: "e2", Text: "第二问"}},
	}
	c.client = stub
	a.forkReply(c, "a1")
	select {
	case entry := <-stub.forked:
		if entry != "e2" {
			t.Fatalf("分叉条目不符：%q", entry)
		}
	case <-time.After(time.Second):
		t.Fatal("未发送分叉请求")
	}
}

func TestForkReplyClonesLastReply(t *testing.T) {
	a, c := newCommandChat()
	c.state.Blocks = branchBlocks()
	stub := &renameStub{cloned: make(chan struct{}, 1)}
	c.client = stub
	a.forkReply(c, "a2")
	select {
	case <-stub.cloned:
	case <-time.After(time.Second):
		t.Fatal("未发送复制请求")
	}
}

func TestApplyForkReplacesSession(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("old", "旧会话", "/tmp/ws", 0, false)
	c.sessionPath = "/tmp/old.jsonl"
	c.draft = "旧草稿"
	c.state.Title = "旧会话"
	c.forking = true
	a.chats = []*chat{c}
	a.selected = "old"
	stub := &renameStub{}
	c.client = stub
	snap := session.Snapshot{
		Meta: session.Meta{
			SessionID:     "new",
			SessionPath:   "/tmp/new.jsonl",
			Title:         "分叉会话",
			Provider:      "p",
			Model:         "m",
			ThinkingLevel: "high",
		},
		Models: []session.Model{{Provider: "p", ID: "m", Name: "模型"}},
		Messages: []domain.Message{
			{Role: domain.RoleUser, Text: "保留的问题"},
		},
	}
	a.applyFork(c, stub, snap)
	if c.id != "new" || c.sessionPath != "/tmp/new.jsonl" || c.title != "分叉会话" {
		t.Fatalf("会话元数据未替换：%+v", c)
	}
	if a.selected != "new" {
		t.Fatalf("当前选择未更新：%q", a.selected)
	}
	if c.state.Title != "分叉会话" || len(c.state.Blocks) != 1 || c.state.Blocks[0].Text != "保留的问题" {
		t.Fatalf("会话历史未替换：%+v", c.state)
	}
	if c.state.ThinkingLevel != "high" || c.model != 0 || c.draft != "" || c.forking {
		t.Fatalf("会话状态未重置：%+v", c)
	}
	if len(c.commands) != len(builtinCommands) || c.commandsLoaded {
		t.Fatalf("命令缓存未重置：%+v loaded=%v", c.commands, c.commandsLoaded)
	}
}
