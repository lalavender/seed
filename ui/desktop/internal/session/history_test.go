package session

import (
	"os"
	"path/filepath"
	"testing"
)

// writeHistoryFile 把 JSONL 行写入临时会话文件，返回路径。
func writeHistoryFile(t *testing.T, lines ...string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "session.jsonl")
	content := ""
	for _, line := range lines {
		content += line + "\n"
	}
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
	return path
}

// TestReadHistoryLeafPath 确认只还原叶子路径上的消息，并带出标题、模型与思考强度。
func TestReadHistoryLeafPath(t *testing.T) {
	path := writeHistoryFile(t,
		`{"type":"session","version":3,"id":"s1"}`,
		`{"type":"thinking_level_change","id":"t1","parentId":null,"thinkingLevel":"high"}`,
		`{"type":"model_change","id":"m1","parentId":"t1","provider":"p","modelId":"m"}`,
		`{"type":"session_info","id":"n1","parentId":"m1","name":"旧标题"}`,
		`{"type":"message","id":"u1","parentId":"n1","message":{"role":"user","content":[{"type":"text","text":"问题"}]}}`,
		`{"type":"message","id":"a1","parentId":"u1","message":{"role":"assistant","content":[{"type":"text","text":"回答"}]}}`,
		`{"type":"message","id":"x1","parentId":"a1","message":{"role":"user","content":[{"type":"text","text":"废弃分支"}]}}`,
		`{"type":"message","id":"u2","parentId":"a1","message":{"role":"user","content":[{"type":"text","text":"继续"}]}}`,
		`{"type":"message","id":"a2","parentId":"u2","message":{"role":"assistant","content":[{"type":"text","text":"完成"}]}}`,
		`{"type":"session_info","id":"n2","parentId":"a2","name":"新标题"}`,
	)
	history, err := ReadHistory(path)
	if err != nil {
		t.Fatalf("ReadHistory：%v", err)
	}
	if history.Title != "新标题" || history.ThinkingLevel != "high" {
		t.Fatalf("元信息不符：%+v", history)
	}
	if history.Model == nil || history.Model.Provider != "p" || history.Model.ID != "m" {
		t.Fatalf("模型不符：%+v", history.Model)
	}
	want := []string{"问题", "回答", "继续", "完成"}
	if len(history.Messages) != len(want) {
		t.Fatalf("消息数 = %d，期望 %d：%+v", len(history.Messages), len(want), history.Messages)
	}
	for i, text := range want {
		if history.Messages[i].Text != text {
			t.Fatalf("第 %d 条消息 = %q，期望 %q", i, history.Messages[i].Text, text)
		}
	}
}

// TestReadHistoryCompactionBoundary 确认压缩前的消息被丢弃，保留 firstKeptEntryId 起的消息。
func TestReadHistoryCompactionBoundary(t *testing.T) {
	path := writeHistoryFile(t,
		`{"type":"session","version":3,"id":"s1"}`,
		`{"type":"message","id":"o1","parentId":null,"message":{"role":"user","content":"旧问题"}}`,
		`{"type":"message","id":"o2","parentId":"o1","message":{"role":"assistant","content":"旧回答"}}`,
		`{"type":"message","id":"k1","parentId":"o2","message":{"role":"user","content":"保留问题"}}`,
		`{"type":"compaction","id":"c1","parentId":"k1","summary":"摘要","firstKeptEntryId":"k1","tokensBefore":100}`,
		`{"type":"message","id":"a1","parentId":"c1","message":{"role":"assistant","content":"保留回答"}}`,
	)
	history, err := ReadHistory(path)
	if err != nil {
		t.Fatalf("ReadHistory：%v", err)
	}
	if len(history.Messages) != 2 {
		t.Fatalf("压缩后消息数 = %d，期望 2：%+v", len(history.Messages), history.Messages)
	}
	if history.Messages[0].Text != "保留问题" || history.Messages[1].Text != "保留回答" {
		t.Fatalf("压缩边界不符：%+v", history.Messages)
	}
}

// TestReadHistoryMissingFile 确认缺失文件返回错误，由界面静默忽略。
func TestReadHistoryMissingFile(t *testing.T) {
	if _, err := ReadHistory(filepath.Join(t.TempDir(), "missing.jsonl")); err == nil {
		t.Fatal("缺失文件应返回错误")
	}
}
