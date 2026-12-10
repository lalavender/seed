package ui

import (
	"testing"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/fonts"
	"seed-desktop/internal/session"
	"seed-desktop/internal/session/fake"
	"seed-desktop/internal/ui/settings"
)

// newPreviewClient 返回带内置模型、命令和插件清单的 fake 客户端。
func newPreviewClient(t *testing.T) *fake.Client {
	t.Helper()
	client, err := fake.New(fake.Config{FixtureDir: "../rpc/fixtures/text_stream"})
	if err != nil {
		t.Fatalf("创建 fake：%v", err)
	}
	t.Cleanup(func() { _ = client.Close() })
	return client
}

// 预览客户端不落库，并补齐新会话的模型、默认模型与技能命令。
func TestPreviewLoadsDraftModelsAndCommands(t *testing.T) {
	client := newPreviewClient(t)
	var gotWorkspace, gotSession string
	var gotLaunch session.Launch
	a := newDraftApp("~/x")
	a.factory = func(workspace, sessionPath string, launch session.Launch) (session.Client, error) {
		gotWorkspace, gotSession, gotLaunch = workspace, sessionPath, launch
		return client, nil
	}
	a.loadDraftPreview(a.pending)
	if gotWorkspace != "~/x" || gotSession != "" || !gotLaunch.Ephemeral {
		t.Fatalf("预览启动参数 = %q %q %+v", gotWorkspace, gotSession, gotLaunch)
	}
	if len(a.pending.models) == 0 {
		t.Fatal("新会话应加载模型列表")
	}
	if current := a.pending.models[a.pending.model]; current.ID != "claude-sonnet-4-5" {
		t.Fatalf("新会话默认模型 = %+v", current)
	}
	if !a.pending.commandsLoaded || len(a.pending.commands) == 0 {
		t.Fatal("新会话应加载技能命令")
	}
}

// 新建会话立即复用工作区预览客户端，不需要先发送消息。
func TestNewSessionLoadsPreview(t *testing.T) {
	client := newPreviewClient(t)
	var gotWorkspace string
	a := newDraftApp("~/x")
	a.factory = func(workspace, sessionPath string, launch session.Launch) (session.Client, error) {
		gotWorkspace = workspace
		return client, nil
	}
	a.startPending("~/y")
	if gotWorkspace != "~/y" {
		t.Fatalf("预览工作区 = %q", gotWorkspace)
	}
	if a.pending == nil || len(a.pending.models) == 0 || len(a.pending.commands) == 0 {
		t.Fatalf("新会话未加载预览数据：%+v", a.pending)
	}
}

// 设置页用预览客户端读取模型目录，不附着聊天会话。
func TestSettingsUsesPreviewCatalog(t *testing.T) {
	client := newPreviewClient(t)
	a := newDraftApp("~/x")
	a.factory = func(string, string, session.Launch) (session.Client, error) {
		return client, nil
	}
	a.openSettings()
	if !a.modelCatalogLoaded || len(a.modelCatalog.Models) == 0 {
		t.Fatalf("设置页未加载模型目录：%+v", a.modelCatalog)
	}
	if a.pending.client != nil {
		t.Fatal("设置页不应附着聊天会话")
	}
}

// 新建会话界面直接显示预览模型与技能命令，不依赖聊天连接。
func TestNewSessionViewShowsPreviewModelsAndSkills(t *testing.T) {
	client := newPreviewClient(t)
	a := newDraftApp("~/x")
	a.settings = settings.State{Font: fonts.UI}
	a.factory = func(string, string, session.Launch) (session.Client, error) {
		return client, nil
	}
	a.loadDraftPreview(a.pending)
	a.pending.draft = "/"
	tt := myui.NewTester(a.layout, 1180, 780)
	if !tt.HasText("Sonnet 4.5") {
		t.Fatalf("新会话未显示预览模型：%v", tt.Texts())
	}
	if !tt.HasText("review") {
		t.Fatalf("新会话未显示预览技能命令：%v", tt.Texts())
	}
}
