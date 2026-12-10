package ui

import (
	"testing"
	"time"

	"seed-desktop/internal/config"
	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components/sidebar"
)

// busyChatWithStub 构造生成中的会话与可记录提示词的客户端。
func busyChatWithStub(t *testing.T) (*app, *chat, *renameStub) {
	t.Helper()
	stub := &renameStub{
		prompts: make(chan string, 4),
		steers:  make(chan string, 4),
	}
	a := &app{side: sidebar.New(), config: config.Store{Path: t.TempDir() + "/settings.json"}}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.client = stub
	c.waiting = true
	c.commands = []session.Command{{Name: "goal-clear", Source: "extension"}}
	return a, c, stub
}

func TestSendExtensionCommandQueuesWhileBusy(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.draft = "/goal-clear"
	a.send(c, "/goal-clear")
	if len(c.queued) != 1 || c.queued[0].text != "/goal-clear" {
		t.Fatalf("生成中扩展命令应进入本地队列：%+v", c.queued)
	}
	select {
	case got := <-stub.prompts:
		t.Fatalf("生成中扩展命令不应立即发送：%q", got)
	case <-time.After(50 * time.Millisecond):
	}
	if c.draft != "" {
		t.Fatalf("排入后草稿应清空：%q", c.draft)
	}
}

func TestSendExtensionCommandWhileIdleSends(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.waiting = false
	c.draft = "/goal-clear"
	a.send(c, "/goal-clear")
	select {
	case got := <-stub.prompts:
		if got != "/goal-clear" {
			t.Fatalf("提示词 = %q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("空闲时扩展命令应立即发送")
	}
	if len(c.queued) != 0 {
		t.Fatalf("空闲发送不应排队：%+v", c.queued)
	}
}

func TestSendQueuesWhileBusy(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.draft = "继续干活"
	c.images = []chatImage{{Name: "a.png", MimeType: "image/png", Data: []byte("png")}}
	a.send(c, "继续干活")
	if len(c.queued) != 1 || c.queued[0].text != "继续干活" || len(c.queued[0].images) != 1 {
		t.Fatalf("生成中应进入本地队列：%+v", c.queued)
	}
	if c.draft != "" || c.images != nil {
		t.Fatalf("排入后草稿与图片应清空：%q %v", c.draft, c.images)
	}
	select {
	case got := <-stub.steers:
		t.Fatalf("排队消息不应立即插话：%q", got)
	case <-time.After(50 * time.Millisecond):
	}
}

func TestSteerQueuedSendsAllAsSteer(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.queued = []queuedMessage{
		{text: "第一条"},
		{text: "第二条"},
	}
	a.steerQueued(c)
	select {
	case got := <-stub.steers:
		if got != "第一条\n\n第二条" {
			t.Fatalf("合并后的插话消息 = %q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("排队消息应作为插话发送")
	}
	if len(c.queued) != 0 {
		t.Fatalf("发送后队列应为空：%+v", c.queued)
	}
}

func TestSteerQueuedWhenIdleSendsPrompt(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.waiting = false
	c.queued = []queuedMessage{{text: "空闲排队"}}
	a.steerQueued(c)
	select {
	case got := <-stub.prompts:
		if got != "空闲排队" {
			t.Fatalf("空闲时排队消息应作为提示词发送：%q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("空闲时排队消息应发送")
	}
}

func TestFinishQueuedSendsPromptAfterNormalEnd(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.waiting = false
	c.queued = []queuedMessage{{text: "回合结束后发送"}}
	a.finishQueued(c)
	select {
	case got := <-stub.prompts:
		if got != "回合结束后发送" {
			t.Fatalf("正常结束后应发送排队消息：%q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("正常结束后应自动发送排队消息")
	}
	if len(c.queued) != 0 {
		t.Fatalf("自动发送后队列应为空：%+v", c.queued)
	}
}

func TestCompletedNormally(t *testing.T) {
	cases := map[string]struct {
		messages []domain.Message
		want     bool
	}{
		"正常结束": {[]domain.Message{{Role: domain.RoleAssistant, StopReason: "stop"}}, true},
		"工具回合": {[]domain.Message{{Role: domain.RoleAssistant, StopReason: "toolUse"}}, true},
		"已中止":  {[]domain.Message{{Role: domain.RoleAssistant, StopReason: "aborted"}}, false},
		"出错":   {[]domain.Message{{Role: domain.RoleAssistant, StopReason: "error"}}, false},
		"无消息":  {nil, false},
	}
	for name, test := range cases {
		if got := completedNormally(test.messages); got != test.want {
			t.Fatalf("%s：completedNormally = %v", name, got)
		}
	}
}

func TestSendIgnoredWhileStopping(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.stopping = true
	c.draft = "保留"
	a.send(c, "停止中")
	select {
	case got := <-stub.steers:
		t.Fatalf("停止中不应发送 steering：%q", got)
	case <-time.After(50 * time.Millisecond):
	}
	if c.draft != "保留" || len(c.queued) != 0 {
		t.Fatalf("停止中应保留草稿且不排队：draft=%q queued=%+v", c.draft, c.queued)
	}
}

func TestStopWaitsForQueuedSend(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.modelDone = make(chan struct{})
	stub.aborted = make(chan struct{}, 1)
	c.queued = []queuedMessage{{text: "补充"}}
	a.steerQueued(c)
	a.stop(c)
	select {
	case <-stub.aborted:
		t.Fatal("停止应等待排队消息发送完成")
	case <-time.After(50 * time.Millisecond):
	}
	close(c.modelDone)
	select {
	case got := <-stub.steers:
		if got != "补充" {
			t.Fatalf("排队消息 = %q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("排队消息未发送")
	}
	select {
	case <-stub.aborted:
	case <-time.After(time.Second):
		t.Fatal("排队消息发出后应中止")
	}
}

func TestEditRemoveQueued(t *testing.T) {
	a, c, _ := busyChatWithStub(t)
	c.draft = "未发送"
	c.queued = []queuedMessage{
		{text: "第一条", images: []chatImage{{Name: "a.png"}}},
		{text: "第二条"},
	}
	a.editQueued(c, 0)
	if c.draft != "未发送\n\n第一条" || len(c.images) != 1 {
		t.Fatalf("编辑应把文本与图片放回输入框：draft=%q images=%+v", c.draft, c.images)
	}
	if len(c.queued) != 1 || c.queued[0].text != "第二条" {
		t.Fatalf("编辑应移除原排队项：%+v", c.queued)
	}
	a.removeQueued(c, 0)
	if len(c.queued) != 0 {
		t.Fatalf("删除后队列应为空：%+v", c.queued)
	}
}

func TestRunGoalCommandWhileBusy(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.draft = "未发送的草稿"
	a.runGoalCommand(c, "/goal-clear")
	select {
	case got := <-stub.prompts:
		if got != "/goal-clear" {
			t.Fatalf("命令 = %q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("生成中 /goal 命令应被发送")
	}
	if c.draft != "未发送的草稿" {
		t.Fatalf("/goal 命令不应改动草稿：%q", c.draft)
	}
}

func TestApplyBatchFlushesOnNormalEnd(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.queued = []queuedMessage{{text: "回合结束后发送"}}
	a.applyBatch(c, []domain.Event{domain.AgentEnded{Messages: []domain.Message{
		{Role: domain.RoleAssistant, StopReason: "stop"},
	}}})
	select {
	case got := <-stub.prompts:
		if got != "回合结束后发送" {
			t.Fatalf("自动发送内容 = %q", got)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("正常结束后应自动发送排队消息")
	}
}

func TestApplyBatchDefersWhileSeedQueueBusy(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.queued = []queuedMessage{{text: "稍后发送"}}
	c.state.Steering = 1
	a.applyBatch(c, []domain.Event{domain.AgentEnded{Messages: []domain.Message{
		{Role: domain.RoleAssistant, StopReason: "stop"},
	}}})
	select {
	case got := <-stub.prompts:
		t.Fatalf("seed 队列未清空时不应发送：%q", got)
	case <-time.After(400 * time.Millisecond):
	}
	if len(c.queued) != 1 {
		t.Fatalf("延后发送时队列应保留：%+v", c.queued)
	}
}

func TestApplyBatchDoesNotFlushAfterStop(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.stopping = true
	c.stopRequested = true
	c.queued = []queuedMessage{{text: "保留"}}
	a.applyBatch(c, []domain.Event{domain.AgentEnded{Messages: []domain.Message{
		{Role: domain.RoleAssistant, StopReason: "stop"},
	}}})
	select {
	case got := <-stub.prompts:
		t.Fatalf("停止后不应自动发送：%q", got)
	case <-time.After(400 * time.Millisecond):
	}
	if len(c.queued) != 1 {
		t.Fatalf("停止后应保留队列：%+v", c.queued)
	}
}

func TestApplyEventDoesNotFlushAfterAbort(t *testing.T) {
	a, c, _ := busyChatWithStub(t)
	c.queued = []queuedMessage{{text: "保留"}}
	a.applyEvent(c, domain.AgentEnded{Messages: []domain.Message{
		{Role: domain.RoleAssistant, StopReason: "aborted"},
	}})
	if len(c.queued) != 1 {
		t.Fatalf("中止后应保留队列：%+v", c.queued)
	}
}

func TestSendQueuedBusySteersOne(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.queued = []queuedMessage{{text: "第一条"}, {text: "第二条"}}
	a.sendQueued(c, 1)
	select {
	case got := <-stub.steers:
		if got != "第二条" {
			t.Fatalf("立即发送内容 = %q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("立即发送应作为插话发出")
	}
	if len(c.queued) != 1 || c.queued[0].text != "第一条" {
		t.Fatalf("立即发送应只移除选中项：%+v", c.queued)
	}
}

// 排队中的扩展命令在回合结束后作为提示词发送，由 seed 扩展处理。
func TestFinishQueuedSendsSlashCommand(t *testing.T) {
	a, c, stub := busyChatWithStub(t)
	c.waiting = false
	c.queued = []queuedMessage{{text: "/goal-clear"}}
	a.finishQueued(c)
	select {
	case got := <-stub.prompts:
		if got != "/goal-clear" {
			t.Fatalf("排队命令 = %q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("排队中的扩展命令应被发送")
	}
	if len(c.queued) != 0 {
		t.Fatalf("发送后队列应为空：%+v", c.queued)
	}
}
