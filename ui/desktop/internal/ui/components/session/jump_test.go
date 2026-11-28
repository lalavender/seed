package sessionui

import (
	"testing"

	"seed-desktop/internal/domain"
)

func TestTurnTarget(t *testing.T) {
	blocks := []domain.Block{
		{ID: "b1", Kind: domain.BlockUser},
		{ID: "b2", Kind: domain.BlockAssistant},
		{ID: "b3", Kind: domain.BlockUser},
		{ID: "b4", Kind: domain.BlockTool},
		{ID: "b5", Kind: domain.BlockAssistant},
		{ID: "b6", Kind: domain.BlockUser},
	}
	tests := []struct {
		name  string
		first int
		delta int
		want  int
	}{
		{"从第一条用户消息向下", 0, 1, 2},
		{"从助手块向下", 4, 1, 5},
		{"从工具块向上", 3, -1, 2},
		{"顶部继续向上", 0, -1, -1},
		{"未布局时向下", -1, 1, 0},
		{"未布局时向上", -1, -1, 5},
		{"末尾继续向下", 5, 1, -1},
	}
	for _, tc := range tests {
		if got := turnTarget(blocks, tc.first, tc.delta); got != tc.want {
			t.Fatalf("%s：turnTarget(%d, %d) = %d，期望 %d", tc.name, tc.first, tc.delta, got, tc.want)
		}
	}
}

func TestBlockIndex(t *testing.T) {
	blocks := []domain.Block{{ID: "b1"}, {ID: "b2"}, {ID: "b3"}, {ID: "b4"}}
	if got := BlockIndex(blocks, "b4"); got != 3 {
		t.Fatalf("块行号 = %d，期望 3", got)
	}
	if got := BlockIndex(blocks, "missing"); got != -1 {
		t.Fatalf("未知块应返回 -1：%d", got)
	}
}
