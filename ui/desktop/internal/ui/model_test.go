package ui

import (
	"path/filepath"
	"testing"
	"time"

	"seed-desktop/internal/config"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components/sidebar"
)

func TestModelIndexOf(t *testing.T) {
	models := []session.Model{
		{Provider: "anthropic", ID: "a"},
		{Provider: "openai", ID: "b"},
	}
	if got := modelIndexOf(models, "openai", "b"); got != 1 {
		t.Fatalf("模型下标不符：%d", got)
	}
	if got := modelIndexOf(models, "x", "y"); got != -1 {
		t.Fatalf("未知模型应返回 -1：%d", got)
	}
}

func TestModelLabelsFor(t *testing.T) {
	c := newChat("s", "会话", "~/x", 0, false)
	if labels := modelLabelsFor(c); len(labels) != 1 || labels[0] != "模型" {
		t.Fatalf("未连接标签不符：%v", labels)
	}
	c.models = []session.Model{
		{Provider: "p", ID: "id-only"},
		{Provider: "p", ID: "x", Name: "显示名"},
	}
	labels := modelLabelsFor(c)
	if labels[0] != "id-only" || labels[1] != "显示名" {
		t.Fatalf("标签不符：%v", labels)
	}
	c.models = append(c.models, session.Model{Provider: "q", ID: "y", Name: "显示名"})
	labels = modelLabelsFor(c)
	if labels[1] != "显示名 · p" || labels[2] != "显示名 · q" {
		t.Fatalf("同名模型应附带 provider：%v", labels)
	}
}

func TestDraftModelAndThinkingQueue(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("draft", "新会话", "~/x", 0, false)
	c.models = []session.Model{
		{Provider: "p", ID: "a"},
		{Provider: "p", ID: "b", Name: "B"},
	}
	a.pending = c
	a.setModel(c, 1)
	if c.model != 1 || c.pendingModel == nil || c.pendingModel.ID != "b" {
		t.Fatalf("草稿模型未排队：%+v pending=%+v", c, c.pendingModel)
	}
	a.setThinking(c, "high")
	if c.state.ThinkingLevel != "high" || c.pendingThinking != "high" {
		t.Fatalf("草稿思考强度未排队：%q/%q", c.state.ThinkingLevel, c.pendingThinking)
	}
}

func TestThinkingPreferencePersists(t *testing.T) {
	store := config.Store{Path: filepath.Join(t.TempDir(), "settings.json")}
	defaultWorkspace := t.TempDir()
	a := newApp(Options{DefaultWorkspace: defaultWorkspace}, store)
	c := newChat("draft", "新会话", "~/x", 0, false)
	c.models = []session.Model{{Provider: "p", ID: "b"}}
	a.pending = c
	a.setThinking(c, "high")
	saved := store.Load().Desktop.ThinkingByModel
	if saved["p/b"] != "high" {
		t.Fatalf("思考强度未写入配置：%+v", saved)
	}
	restored := newApp(Options{DefaultWorkspace: defaultWorkspace}, store)
	if restored.thinkingByModel["p/b"] != "high" {
		t.Fatalf("重启后未恢复思考强度：%+v", restored.thinkingByModel)
	}
}

func TestTakeLaunch(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("draft", "新会话", "~/x", 0, false)
	model := session.Model{Provider: "p", ID: "b"}
	c.pendingModel = &model
	c.pendingThinking = "high"
	launch := a.takeLaunch(c)
	if launch != (session.Launch{Provider: "p", Model: "b"}) {
		t.Fatalf("启动参数不符：%+v", launch)
	}
	if c.pendingModel != nil {
		t.Fatalf("模型预选未清空：%+v", c.pendingModel)
	}
	if c.pendingThinking != "high" {
		t.Fatalf("思考强度应保留等待附着后下发：%q", c.pendingThinking)
	}
	if c.launch != launch {
		t.Fatalf("启动参数未保留用于重试：%+v", c.launch)
	}
	existing := newChat("s1", "会话", "~/x", 0, true)
	existing.sessionPath = "/tmp/s1.jsonl"
	existing.pendingThinking = "low"
	if got := a.takeLaunch(existing); got != (session.Launch{}) {
		t.Fatalf("已有会话不应带启动参数：%+v", got)
	}
	if existing.pendingThinking != "low" {
		t.Fatal("已有会话的预选不应被清空")
	}
}

func TestSetModelAppliesPreferredThinking(t *testing.T) {
	a := &app{
		side:            sidebar.New(),
		thinkingByModel: map[string]string{"p/b": "high"},
	}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.models = []session.Model{
		{Provider: "p", ID: "a"},
		{Provider: "p", ID: "b", Name: "B"},
	}
	c.state.ThinkingLevel = "low"
	stub := &renameStub{
		modelSet: make(chan string, 1),
		thinking: make(chan string, 1),
	}
	c.client = stub
	a.chats = []*chat{c}
	a.selected = c.id
	a.setModel(c, 1)
	if c.model != 1 || c.state.ThinkingLevel != "high" {
		t.Fatalf("切换后模型/档位不符：%d/%q", c.model, c.state.ThinkingLevel)
	}
	select {
	case got := <-stub.modelSet:
		if got != "p/b" {
			t.Fatalf("模型请求不符：%q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("未发送模型切换")
	}
	select {
	case got := <-stub.thinking:
		if got != "high" {
			t.Fatalf("恢复档位不符：%q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("未应用偏好思考强度")
	}
}
