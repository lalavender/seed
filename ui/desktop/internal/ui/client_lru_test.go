package ui

import (
	"fmt"
	"testing"
	"time"

	"seed-desktop/internal/ui/components/sidebar"
)

// clientChats 构造带已附着客户端的会话；返回关闭通知，便于断言哪个客户端被回收。
func clientChats(count int) (*app, map[string]chan struct{}) {
	a := &app{side: sidebar.New()}
	closed := make(map[string]chan struct{}, count)
	for i := 1; i <= count; i++ {
		id := fmt.Sprintf("s%d", i)
		ch := make(chan struct{}, 1)
		c := newChat(id, id, "~/x", 0, true)
		c.client = &renameStub{closed: ch}
		c.attached = true
		closed[id] = ch
		a.chats = append(a.chats, c)
	}
	return a, closed
}

func waitClosed(t *testing.T, closed <-chan struct{}, id string) {
	t.Helper()
	select {
	case <-closed:
	case <-time.After(time.Second):
		t.Fatalf("%s 的客户端未关闭", id)
	}
}

// TestSelectSessionBoundsIdleClients 确认切换会话后只保留最近活动的客户端。
func TestSelectSessionBoundsIdleClients(t *testing.T) {
	a, closed := clientChats(5)
	a.selected = "s1"

	a.selectSession("s5")

	waitClosed(t, closed["s1"], "s1")
	waitClosed(t, closed["s2"], "s2")
	for _, id := range []string{"s3", "s4", "s5"} {
		if c := a.findChat(id); c == nil || c.client == nil {
			t.Fatalf("%s 应保留客户端", id)
		}
	}
}

// TestSelectSessionKeepsBusyClient 确认忙会话不被回收，即使它最久未使用。
func TestSelectSessionKeepsBusyClient(t *testing.T) {
	a, closed := clientChats(4)
	a.selected = "s1"
	a.chats[0].waiting = true

	a.selectSession("s4")

	waitClosed(t, closed["s2"], "s2")
	if c := a.findChat("s1"); c == nil || c.client == nil {
		t.Fatal("生成中的会话不应被回收")
	}
	for _, id := range []string{"s3", "s4"} {
		if c := a.findChat(id); c == nil || c.client == nil {
			t.Fatalf("%s 应保留客户端", id)
		}
	}
}

// TestNextIdleDeadline 确认一次回收定时器取最早的会话到期时间，零值会话被忽略。
func TestNextIdleDeadline(t *testing.T) {
	now := time.Now()
	early := newChat("s1", "s1", "~/x", 0, true)
	early.lastActive = now
	late := newChat("s2", "s2", "~/x", 0, true)
	late.lastActive = now.Add(10 * time.Minute)
	unused := newChat("s3", "s3", "~/x", 0, true)

	got := nextIdleDeadline([]*chat{late, unused, early})
	want := now.Add(idleClientTTL)
	if !got.Equal(want) {
		t.Fatalf("到期时间 = %v，期望 %v", got, want)
	}
	if !nextIdleDeadline(nil).IsZero() {
		t.Fatal("没有客户端时应返回零值")
	}
}

// TestReclaimIdleClients 确认长时间无活动的客户端被回收，忙会话与最近活动会话保留。
func TestReclaimIdleClients(t *testing.T) {
	a, closed := clientChats(3)
	now := time.Now()
	a.chats[0].lastActive = now.Add(-2 * idleClientTTL)
	a.chats[1].lastActive = now.Add(-2 * idleClientTTL)
	a.chats[1].waiting = true
	a.chats[2].lastActive = now

	a.reclaimIdleClients(now)

	waitClosed(t, closed["s1"], "s1")
	idle := a.findChat("s1")
	if idle.client != nil || idle.attached {
		t.Fatal("空闲会话应释放客户端")
	}
	for _, id := range []string{"s2", "s3"} {
		if c := a.findChat(id); c == nil || c.client == nil {
			t.Fatalf("%s 不应被回收", id)
		}
	}
}
