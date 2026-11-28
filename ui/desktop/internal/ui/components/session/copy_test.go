package sessionui

import (
	"testing"

	"seed-desktop/internal/domain"
)

func TestReplyTextJoinsCurrentTurn(t *testing.T) {
	blocks := []domain.Block{
		{ID: "u1", Kind: domain.BlockUser, Text: "第一个问题"},
		{ID: "a1", Kind: domain.BlockAssistant, Text: "先检查"},
		{ID: "t1", Kind: domain.BlockTool, ToolName: "bash", ToolOutput: "ok"},
		{ID: "a2", Kind: domain.BlockAssistant, Text: "最终回答"},
		{ID: "u2", Kind: domain.BlockUser, Text: "第二个问题"},
		{ID: "a3", Kind: domain.BlockAssistant, Text: "下一轮回答"},
	}
	want := "先检查\n\n最终回答"
	if got := ReplyText(blocks, "a1"); got != want {
		t.Fatalf("第一轮复制文本 = %q，期望 %q", got, want)
	}
	if got := ReplyText(blocks, "a2"); got != want {
		t.Fatalf("第一轮复制文本 = %q，期望 %q", got, want)
	}
	if got := ReplyText(blocks, "a3"); got != "下一轮回答" {
		t.Fatalf("第二轮复制文本 = %q", got)
	}
	if got := ReplyText(blocks, "missing"); got != "" {
		t.Fatalf("未知块应返回空文本：%q", got)
	}
}

func TestReplyTextWithoutUserBoundary(t *testing.T) {
	blocks := []domain.Block{
		{ID: "a1", Kind: domain.BlockAssistant, Text: "开场"},
		{ID: "a2", Kind: domain.BlockThinking, Text: "思考"},
		{ID: "a3", Kind: domain.BlockAssistant, Text: "继续"},
	}
	if got := ReplyText(blocks, "a1"); got != "开场\n\n继续" {
		t.Fatalf("无用户边界时应聚合到会话末尾：%q", got)
	}
}
