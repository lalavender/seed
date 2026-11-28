package sessionui

import (
	"testing"

	"seed-desktop/internal/domain"
)

func TestTurnItems(t *testing.T) {
	blocks := []domain.Block{
		{ID: "b1", Kind: domain.BlockUser, Text: "## 修复登录\n补充细节"},
		{ID: "b2", Kind: domain.BlockAssistant, Text: "已修复"},
		{ID: "b3", Kind: domain.BlockTool, ToolName: "bash"},
		{ID: "b4", Kind: domain.BlockUser, Text: ""},
	}
	turns := Turns(blocks)
	if len(turns) != 2 {
		t.Fatalf("轮次数 = %d，期望 2", len(turns))
	}
	if turns[0].ID != "b1" || turns[0].Row != 0 {
		t.Fatalf("第一轮不符：%+v", turns[0])
	}
	if turns[1].ID != "b4" || turns[1].Row != 3 {
		t.Fatalf("第二轮不符：%+v", turns[1])
	}
}

func TestTurnItemsEmpty(t *testing.T) {
	turns := Turns([]domain.Block{{ID: "b1", Kind: domain.BlockAssistant, Text: "只有助手消息"}})
	if len(turns) != 0 {
		t.Fatalf("没有用户消息时不应有刻度：%+v", turns)
	}
}
