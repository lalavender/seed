package sessionui

import (
	"testing"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/ui/components"
)

func TestTurnTarget(t *testing.T) {
	rows := []components.TranscriptRow{
		{ID: "u1", Kind: components.RowUser},
		{ID: "p1", Kind: components.RowProcess},
		{ID: "u2", Kind: components.RowUser},
		{ID: "a1", Kind: components.RowAssistant},
		{ID: "p2", Kind: components.RowProcess},
		{ID: "u3", Kind: components.RowUser},
	}
	tests := []struct {
		name  string
		first int
		delta int
		want  int
	}{
		{"从第一条用户消息向下", 0, 1, 2},
		{"从助手行向下", 3, 1, 5},
		{"从过程行向上", 4, -1, 2},
		{"顶部继续向上", 0, -1, -1},
		{"未布局时向下", -1, 1, 0},
		{"未布局时向上", -1, -1, 5},
		{"末尾继续向下", 5, 1, -1},
	}
	for _, tc := range tests {
		if got := turnTarget(rows, tc.first, tc.delta); got != tc.want {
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
