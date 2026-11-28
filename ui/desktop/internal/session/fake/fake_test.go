package fake

import (
	"context"
	"path/filepath"
	"testing"
	"time"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
)

// fixtureDir 返回 internal/rpc/fixtures 下的场景目录。
func fixtureDir(t *testing.T, scenario string) string {
	t.Helper()
	return filepath.Join("..", "..", "rpc", "fixtures", scenario)
}

// newClient 创建指向 text_stream 的 fake。
func newClient(t *testing.T, delay time.Duration) *Client {
	t.Helper()
	c, err := New(Config{FixtureDir: fixtureDir(t, "text_stream"), Delay: delay})
	if err != nil {
		t.Fatalf("创建 fake：%v", err)
	}
	return c
}

// nextEvent 在超时内读取一个事件。
func nextEvent(t *testing.T, ch <-chan domain.Event, timeout time.Duration) domain.Event {
	t.Helper()
	select {
	case ev, ok := <-ch:
		if !ok {
			t.Fatal("事件通道已关闭")
		}
		return ev
	case <-time.After(timeout):
		t.Fatal("等待事件超时")
	}
	return nil
}

func TestAttachAndSetModel(t *testing.T) {
	c := newClient(t, time.Millisecond)
	defer c.Close()
	snap, err := c.Attach(context.Background())
	if err != nil {
		t.Fatalf("Attach：%v", err)
	}
	if snap.Meta.Title != "TUI 差分渲染分析" || len(snap.Messages) != 6 {
		t.Fatalf("快照 = %+v", snap.Meta)
	}
	if snap.Meta.Model != "claude-sonnet-4-5" {
		t.Fatalf("初始模型 = %q", snap.Meta.Model)
	}
	if err := c.SetModel(context.Background(), "openai", "gpt-5.1"); err != nil {
		t.Fatalf("SetModel：%v", err)
	}
	snap, err = c.Attach(context.Background())
	if err != nil {
		t.Fatalf("再次 Attach：%v", err)
	}
	if snap.Meta.Provider != "openai" || snap.Meta.Model != "gpt-5.1" {
		t.Fatalf("切换后模型 = %s/%s", snap.Meta.Provider, snap.Meta.Model)
	}
}

func TestReplayTextStream(t *testing.T) {
	c := newClient(t, time.Millisecond)
	defer c.Close()
	if err := c.Prompt(context.Background(), session.Prompt{Text: "我的问题"}); err != nil {
		t.Fatalf("Prompt：%v", err)
	}
	var state domain.SessionState
	deadline := time.Now().Add(2 * time.Second)
	for {
		if time.Now().After(deadline) {
			t.Fatal("回放未在 2s 内结束")
		}
		ev := nextEvent(t, c.Events(), time.Second)
		state = domain.Reduce(state, ev)
		if _, ok := ev.(domain.AgentEnded); ok {
			break
		}
	}
	if state.Stream != domain.StreamIdle {
		t.Fatalf("流状态 = %q，期望 idle", state.Stream)
	}
	if len(state.Blocks) != 2 {
		t.Fatalf("块数 = %d，期望 2", len(state.Blocks))
	}
	if state.Blocks[0].Kind != domain.BlockUser || state.Blocks[0].Text != "我的问题" {
		t.Fatalf("用户块 = %+v", state.Blocks[0])
	}
	if state.Blocks[1].Kind != domain.BlockAssistant || state.Blocks[1].Text != "差分渲染只重写变化的行。" {
		t.Fatalf("助手块 = %+v", state.Blocks[1])
	}
}

func TestAbortStopsReplay(t *testing.T) {
	c := newClient(t, 5*time.Millisecond)
	defer c.Close()
	if err := c.Prompt(context.Background(), session.Prompt{Text: "问题"}); err != nil {
		t.Fatalf("Prompt：%v", err)
	}
	_ = nextEvent(t, c.Events(), time.Second)
	errc := make(chan error, 1)
	go func() { errc <- c.Abort(context.Background()) }()
	var state domain.SessionState
	for {
		ev := nextEvent(t, c.Events(), time.Second)
		state = domain.Reduce(state, ev)
		if _, ok := ev.(domain.Interrupted); ok {
			break
		}
	}
	if err := <-errc; err != nil {
		t.Fatalf("Abort：%v", err)
	}
	if state.Stream != domain.StreamAborted {
		t.Fatalf("流状态 = %q，期望 aborted", state.Stream)
	}
	select {
	case ev := <-c.Events():
		t.Fatalf("中止后仍收到事件 %T", ev)
	case <-time.After(100 * time.Millisecond):
	}
}

func TestContextCancellation(t *testing.T) {
	c := newClient(t, 20*time.Millisecond)
	defer c.Close()
	ctx, cancel := context.WithCancel(context.Background())
	if err := c.Prompt(ctx, session.Prompt{Text: "问题"}); err != nil {
		t.Fatalf("Prompt：%v", err)
	}
	_ = nextEvent(t, c.Events(), time.Second)
	cancel()
	select {
	case ev := <-c.Events():
		t.Fatalf("取消后仍收到事件 %T", ev)
	case <-time.After(150 * time.Millisecond):
	}
}

func TestCloseClosesEvents(t *testing.T) {
	c := newClient(t, time.Millisecond)
	if err := c.Prompt(context.Background(), session.Prompt{Text: "问题"}); err != nil {
		t.Fatalf("Prompt：%v", err)
	}
	if err := c.Close(); err != nil {
		t.Fatalf("Close：%v", err)
	}
	if _, ok := <-c.Events(); ok {
		t.Fatal("关闭后事件通道仍有数据")
	}
	if err := c.Prompt(context.Background(), session.Prompt{Text: "再来"}); err == nil {
		t.Fatal("关闭后 Prompt 应报错")
	}
	if _, err := c.Attach(context.Background()); err == nil {
		t.Fatal("关闭后 Attach 应报错")
	}
	if err := c.Close(); err != nil {
		t.Fatalf("重复 Close：%v", err)
	}
}

func TestNewMissingFixture(t *testing.T) {
	if _, err := New(Config{FixtureDir: filepath.Join(t.TempDir(), "nope")}); err == nil {
		t.Fatal("缺失 fixture 应报错")
	}
}
