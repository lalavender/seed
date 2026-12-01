package ui

import (
	"testing"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/ui/components/sidebar"
)

func TestNavigateHistory(t *testing.T) {
	a, c := newCommandChat()
	c.history = []string{"最新", "中间", "最旧"}
	c.historyIndex = -1

	cases := []struct {
		text    string
		delta   int
		want    string
		handled bool
	}{
		{"", -1, "最新", true},
		{"最新", -1, "中间", true},
		{"中间", -1, "最旧", true},
		{"最旧", -1, "最旧", true},
		{"最旧", 1, "中间", true},
		{"中间", 1, "最新", true},
		{"最新", 1, "", true},
		{"", 1, "", false},
	}
	for _, tc := range cases {
		got, handled := a.navigateHistory(c, tc.text, tc.delta, tc.text == "")
		if got != tc.want || handled != tc.handled {
			t.Fatalf("navigateHistory(%q, %d) = (%q, %v)，期望 (%q, %v)",
				tc.text, tc.delta, got, handled, tc.want, tc.handled)
		}
	}
}

func TestHistoryIgnoresNonEmptyDraft(t *testing.T) {
	a, c := newCommandChat()
	c.history = []string{"旧问题"}
	c.historyIndex = -1
	if text, handled := a.navigateHistory(c, "正在输入", -1, false); handled || text != "正在输入" {
		t.Fatalf("光标不在开头时不应浏览历史：%q handled=%v", text, handled)
	}
	if text, handled := a.navigateHistory(c, "正在输入", -1, true); !handled || text != "旧问题" {
		t.Fatalf("光标在开头时应浏览历史：%q handled=%v", text, handled)
	}
	if text, handled := a.navigateHistory(c, "旧问题", 1, false); !handled || text != "正在输入" {
		t.Fatalf("下翻应恢复原草稿：%q handled=%v", text, handled)
	}
}

func TestHistoryEditEndsBrowsing(t *testing.T) {
	a, c := newCommandChat()
	c.history = []string{"旧问题"}
	if text, handled := a.navigateHistory(c, "", -1, true); !handled || text != "旧问题" {
		t.Fatalf("首次上翻失败：%q handled=%v", text, handled)
	}
	if text, handled := a.navigateHistory(c, "旧问题改", -1, false); handled || text != "旧问题改" {
		t.Fatalf("编辑后应退出浏览：%q handled=%v", text, handled)
	}
	if c.historyIndex != -1 || c.historyDraft != "" {
		t.Fatalf("浏览状态未清理：%+v", c)
	}
}

func TestRecordHistory(t *testing.T) {
	a, c := newCommandChat()
	a.recordHistory(c, " 第一条 ")
	a.recordHistory(c, "第一条")
	if len(c.history) != 1 || c.history[0] != "第一条" {
		t.Fatalf("重复输入不应重复入栈：%+v", c.history)
	}
	a.recordHistory(c, "第二条")
	if len(c.history) != 2 || c.history[0] != "第二条" || c.history[1] != "第一条" {
		t.Fatalf("历史顺序不符：%+v", c.history)
	}
	for i := 0; i < inputHistoryLimit+5; i++ {
		a.recordHistory(c, "批量"+string(rune('a'+i%26))+"-"+string(rune('a'+i/26)))
	}
	if len(c.history) != inputHistoryLimit {
		t.Fatalf("历史应限制在 %d 条：%d", inputHistoryLimit, len(c.history))
	}
}

func TestHistoryFromBlocks(t *testing.T) {
	blocks := []domain.Block{
		{Kind: domain.BlockUser, Text: "第一问"},
		{Kind: domain.BlockAssistant, Text: "回答"},
		{Kind: domain.BlockUser, Text: "第二问"},
		{Kind: domain.BlockUser, Text: "第二问"},
		{Kind: domain.BlockUser, Text: "第三问"},
	}
	history := historyFromBlocks(blocks)
	want := []string{"第三问", "第二问", "第一问"}
	if len(history) != len(want) {
		t.Fatalf("历史条目不符：%+v", history)
	}
	for i := range want {
		if history[i] != want[i] {
			t.Fatalf("历史顺序不符：%+v", history)
		}
	}
}

func TestSendRecordsHistory(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.attached = true
	c.connecting = true
	a.chats = []*chat{c}
	a.selected = c.id
	a.send(c, "第一条")
	a.send(c, "第二条")
	if len(c.history) != 2 || c.history[0] != "第二条" || c.history[1] != "第一条" {
		t.Fatalf("发送后历史不符：%+v", c.history)
	}
	a.send(c, "/session")
	if len(c.history) != 2 {
		t.Fatalf("本地命令不应进入历史：%+v", c.history)
	}
}
