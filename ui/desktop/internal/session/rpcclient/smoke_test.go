package rpcclient

import (
	"context"
	"os"
	"testing"
	"time"

	"seed-desktop/internal/session"
)

// TestSmokeRealSeed 手动验证真实 seed 子进程；设置 SEED_RPC_SMOKE_DIR 后运行。
// 只做列出会话与附着，不发送 prompt，不产生模型调用。
func TestSmokeRealSeed(t *testing.T) {
	dir := os.Getenv("SEED_RPC_SMOKE_DIR")
	if dir == "" {
		t.Skip("设置 SEED_RPC_SMOKE_DIR 启用真实 seed 冒烟测试")
	}
	command := []string{"uv", "run", "--no-sync", "seed"}
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	entries, err := ListSessions(ctx, Options{Command: command, Dir: dir})
	if err != nil {
		t.Fatalf("list_sessions：%v", err)
	}
	t.Logf("发现 %d 个会话", len(entries))
	client, err := New(Options{Command: command, Dir: dir})
	if err != nil {
		t.Fatalf("启动：%v", err)
	}
	defer func() { _ = client.Close() }()
	snap, err := client.Attach(ctx)
	if err != nil {
		t.Fatalf("Attach：%v", err)
	}
	if snap.Meta.SessionID == "" {
		t.Fatal("缺少会话 ID")
	}
	t.Logf("attach：id=%s title=%q model=%s/%s messages=%d",
		snap.Meta.SessionID, snap.Meta.Title, snap.Meta.Provider, snap.Meta.Model, len(snap.Messages))
	usage, err := client.Stats(ctx)
	if err != nil {
		t.Fatalf("get_session_stats：%v", err)
	}
	percent := -1.0
	if usage.Percent != nil {
		percent = *usage.Percent
	}
	tokens := -1
	if usage.Tokens != nil {
		tokens = *usage.Tokens
	}
	t.Logf("context：tokens=%d window=%d percent=%.1f", tokens, usage.Window, percent)
}

// TestSmokeDraftSettings 验证无会话进程上设置模型与思考强度的响应；不发送 prompt。
func TestSmokeDraftSettings(t *testing.T) {
	dir := os.Getenv("SEED_RPC_SMOKE_DIR")
	if dir == "" {
		t.Skip("设置 SEED_RPC_SMOKE_DIR 启用真实 seed 冒烟测试")
	}
	command := []string{"uv", "run", "--no-sync", "--project", dir, "seed"}
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	defer cancel()
	client, err := New(Options{
		Command:   command,
		Dir:       dir,
		ExtraArgs: []string{"--no-session"},
	})
	if err != nil {
		t.Fatalf("启动：%v", err)
	}
	defer func() { _ = client.Close() }()
	snap, err := client.Attach(ctx)
	if err != nil {
		t.Fatalf("Attach：%v", err)
	}
	t.Logf("可用模型 %d 个，当前 %s/%s", len(snap.Models), snap.Meta.Provider, snap.Meta.Model)
	if err := client.SetModel(ctx, snap.Meta.Provider, snap.Meta.Model); err != nil {
		t.Fatalf("set_model：%v", err)
	}
	start := time.Now()
	if err := client.SetThinking(ctx, "high"); err != nil {
		t.Fatalf("set_thinking_level：%v（耗时 %v）", err, time.Since(start))
	}
	t.Logf("set_thinking_level 成功，耗时 %v", time.Since(start))

	if len(snap.Models) > 1 {
		target := snap.Models[1]
		for _, m := range snap.Models {
			if m.Provider == snap.Meta.Provider && m.ID != snap.Meta.Model {
				target = m
				break
			}
		}
		t.Logf("切换模型到 %s/%s", target.Provider, target.ID)
		start = time.Now()
		if err := client.SetModel(ctx, target.Provider, target.ID); err != nil {
			t.Logf("set_model 返回错误（继续验证思考强度）：%v", err)
		} else {
			t.Logf("set_model 成功，耗时 %v", time.Since(start))
		}
		start = time.Now()
		if err := client.SetThinking(ctx, "xhigh"); err != nil {
			t.Fatalf("切换模型后 set_thinking_level：%v（耗时 %v）", err, time.Since(start))
		}
		t.Logf("切换模型后 set_thinking_level 成功，耗时 %v", time.Since(start))
	}

	target := snap.Models[0]
	for _, m := range snap.Models {
		if m.Provider == snap.Meta.Provider && m.ID != snap.Meta.Model {
			target = m
			break
		}
	}
	flagged, err := New(Options{
		Command:   command,
		Dir:       dir,
		ExtraArgs: []string{"--no-session"},
		Launch: session.Launch{
			Provider: target.Provider,
			Model:    target.ID,
		},
	})
	if err != nil {
		t.Fatalf("启动带预选的客户端：%v", err)
	}
	flaggedSnap, err := flagged.Attach(ctx)
	if err != nil {
		t.Fatalf("带预选 Attach：%v", err)
	}
	t.Logf("带预选启动：model=%s/%s thinking=%s",
		flaggedSnap.Meta.Provider, flaggedSnap.Meta.Model, flaggedSnap.Meta.ThinkingLevel)
	if flaggedSnap.Meta.Model != target.ID {
		t.Fatalf("预选模型未生效：%q，期望 %q", flaggedSnap.Meta.Model, target.ID)
	}
	t.Logf("启动参数思考强度当前为 %q（由会话默认值/模型夹取决定）", flaggedSnap.Meta.ThinkingLevel)
	start = time.Now()
	if err := flagged.SetThinking(ctx, "high"); err != nil {
		t.Fatalf("带启动参数的新会话 set_thinking_level：%v（耗时 %v）", err, time.Since(start))
	}
	t.Logf("带启动参数的新会话 set_thinking_level 成功，耗时 %v", time.Since(start))
	_ = flagged.Close()

	concurrent, err := New(Options{
		Command:   command,
		Dir:       dir,
		ExtraArgs: []string{"--no-session"},
	})
	if err != nil {
		t.Fatalf("启动并发客户端：%v", err)
	}
	defer func() { _ = concurrent.Close() }()
	go func() { _, _ = concurrent.Attach(ctx) }()
	time.Sleep(300 * time.Millisecond)
	start = time.Now()
	if err := concurrent.SetThinking(ctx, "low"); err != nil {
		t.Fatalf("连接中 set_thinking_level：%v（耗时 %v）", err, time.Since(start))
	}
	t.Logf("连接中 set_thinking_level 成功，耗时 %v", time.Since(start))
}
