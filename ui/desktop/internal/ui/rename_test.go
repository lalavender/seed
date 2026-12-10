package ui

import (
	"context"
	"testing"
	"time"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components/sidebar"
)

// renameStub 记录 Rename/SetThinking 调用，其余方法最小实现。
type renameStub struct {
	renamed      chan string
	thinking     chan string
	modelSet     chan string
	compacted    chan string
	forked       chan string
	cloned       chan struct{}
	prompts      chan string
	steers       chan string
	childPath    chan string
	sessions     []session.Entry
	childMsgs    []domain.Message
	forkMessages []session.ForkMessage
	snapshot     session.Snapshot
	aborted      chan struct{}
	closed       chan struct{}
	err          error
}

func (r *renameStub) Attach(context.Context) (session.Snapshot, error) {
	return r.snapshot, r.err
}
func (r *renameStub) Prompt(_ context.Context, p session.Prompt) error {
	if r.prompts != nil {
		r.prompts <- p.Text
	}
	return r.err
}
func (r *renameStub) Steer(_ context.Context, p session.Prompt) error {
	if r.steers != nil {
		r.steers <- p.Text
	}
	return r.err
}
func (r *renameStub) SetModel(_ context.Context, provider, id string) error {
	if r.modelSet != nil {
		r.modelSet <- provider + "/" + id
	}
	return r.err
}
func (r *renameStub) Events() <-chan domain.Event { return nil }
func (r *renameStub) Close() error {
	if r.closed != nil {
		r.closed <- struct{}{}
	}
	return nil
}
func (r *renameStub) Abort(context.Context) error {
	if r.aborted != nil {
		r.aborted <- struct{}{}
	}
	return r.err
}
func (r *renameStub) Rename(_ context.Context, name string) error {
	r.renamed <- name
	return r.err
}
func (r *renameStub) SetThinking(_ context.Context, level string) error {
	r.thinking <- level
	return r.err
}
func (r *renameStub) Commands(context.Context) ([]session.Command, error) { return nil, nil }
func (r *renameStub) ListSessions(context.Context) ([]session.Entry, error) {
	return r.sessions, r.err
}
func (r *renameStub) SessionMessages(_ context.Context, sessionPath string) ([]domain.Message, error) {
	if r.childPath != nil {
		r.childPath <- sessionPath
	}
	return r.childMsgs, r.err
}
func (r *renameStub) Stats(context.Context) (session.ContextUsage, error) {
	return session.ContextUsage{}, nil
}
func (r *renameStub) Compact(_ context.Context, instructions string) error {
	if r.compacted != nil {
		r.compacted <- instructions
	}
	return r.err
}
func (r *renameStub) ForkMessages(context.Context) ([]session.ForkMessage, error) {
	return r.forkMessages, r.err
}
func (r *renameStub) Fork(_ context.Context, entryID string) error {
	if r.forked != nil {
		r.forked <- entryID
	}
	return r.err
}
func (r *renameStub) Clone(context.Context) error {
	if r.cloned != nil {
		r.cloned <- struct{}{}
	}
	return r.err
}
func (r *renameStub) Plugins(context.Context) (session.PluginList, error) {
	return session.PluginList{}, r.err
}
func (r *renameStub) SetPluginEnabled(context.Context, session.PluginKind, string, bool) (session.PluginList, error) {
	return session.PluginList{}, r.err
}
func (r *renameStub) DeletePlugin(context.Context, session.PluginKind, string) (session.PluginList, error) {
	return session.PluginList{}, r.err
}
func (r *renameStub) AddSkill(context.Context, string, string) (session.PluginList, error) {
	return session.PluginList{}, r.err
}
func (r *renameStub) GetModelCatalog(context.Context) (session.ModelCatalog, error) {
	return session.ModelCatalog{}, r.err
}
func (r *renameStub) SaveCustomModel(context.Context, session.CustomProviderInput) (session.ModelCatalog, error) {
	return session.ModelCatalog{}, r.err
}
func (r *renameStub) DeleteCustomProvider(context.Context, string) (session.ModelCatalog, error) {
	return session.ModelCatalog{}, r.err
}
func (r *renameStub) TestModel(context.Context, string, string) (session.ModelTestResult, error) {
	return session.ModelTestResult{}, r.err
}

func TestRenameSessionSendsToClient(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "旧标题", "~/x", 0, false)
	c.state.Title = "旧标题"
	stub := &renameStub{renamed: make(chan string, 1)}
	c.client = stub
	a.chats = []*chat{c}
	a.selected = c.id
	a.renameSession(c, "新标题")
	if c.displayTitle() != "新标题" {
		t.Fatalf("界面标题未更新：%q", c.displayTitle())
	}
	select {
	case got := <-stub.renamed:
		if got != "新标题" {
			t.Fatalf("发送的名称不符：%q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("未发送重命名命令")
	}
}

func TestSetThinkingSendsToClient(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.state.ThinkingLevel = "low"
	stub := &renameStub{thinking: make(chan string, 1)}
	c.client = stub
	a.chats = []*chat{c}
	a.selected = c.id
	a.setThinking(c, "high")
	if c.state.ThinkingLevel != "high" {
		t.Fatalf("界面档位未更新：%q", c.state.ThinkingLevel)
	}
	select {
	case got := <-stub.thinking:
		if got != "high" {
			t.Fatalf("发送的档位不符：%q", got)
		}
	case <-time.After(time.Second):
		t.Fatal("未发送思考强度命令")
	}
}

func TestStopWaitsForPromptResponse(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, false)
	stub := &renameStub{aborted: make(chan struct{}, 1)}
	c.client = stub
	c.promptDone = make(chan struct{})
	a.stop(c)
	select {
	case <-stub.aborted:
		t.Fatal("prompt 未返回前不应发送 abort")
	case <-time.After(100 * time.Millisecond):
	}
	close(c.promptDone)
	select {
	case <-stub.aborted:
	case <-time.After(time.Second):
		t.Fatal("未发送 abort")
	}
	if !c.stopping {
		t.Fatal("应进入停止中状态")
	}
}

func TestStatusStopping(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.stopping = true
	if got := a.status(c); got != "停止中" {
		t.Fatalf("status = %q", got)
	}
}
