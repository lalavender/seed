package components

import (
	"testing"

	"seed-desktop/internal/domain"
)

func TestTranscriptRowsKeepsOrderAndFoldsRuns(t *testing.T) {
	blocks := []domain.Block{
		{ID: "u1", Kind: domain.BlockUser, Text: "问题"},
		{ID: "t1", Kind: domain.BlockThinking, Text: "思考"},
		{ID: "x1", Kind: domain.BlockTool, ToolName: "bash"},
		{ID: "a1", Kind: domain.BlockAssistant, Text: "先说明"},
		{ID: "x2", Kind: domain.BlockTool, ToolName: "read"},
		{ID: "a2", Kind: domain.BlockAssistant, Text: "最终回复"},
		{ID: "n1", Kind: domain.BlockNotice, Text: "提示"},
		{ID: "u2", Kind: domain.BlockUser, Text: "下一问"},
		{ID: "a3", Kind: domain.BlockAssistant, Text: "下一答"},
		{ID: "a4", Kind: domain.BlockAssistant, Text: "  "},
	}
	rows := TranscriptRows(blocks)
	kinds := make([]TranscriptRowKind, len(rows))
	ids := make([]string, len(rows))
	for i, row := range rows {
		kinds[i] = row.Kind
		ids[i] = row.ID
	}
	wantKinds := []TranscriptRowKind{
		RowUser, RowProcess, RowAssistant, RowProcess, RowAssistant, RowNotice, RowUser, RowAssistant,
	}
	if len(kinds) != len(wantKinds) {
		t.Fatalf("行数不符：%v", ids)
	}
	for i := range wantKinds {
		if kinds[i] != wantKinds[i] {
			t.Fatalf("第 %d 行类型不符：%v", i, kinds)
		}
	}
	if first := rows[1]; len(first.Blocks) != 2 || first.Blocks[0].ID != "t1" || first.Blocks[1].ID != "x1" {
		t.Fatalf("首段过程组内容不符：%+v", first.Blocks)
	}
	if second := rows[3]; len(second.Blocks) != 1 || second.Blocks[0].ID != "x2" {
		t.Fatalf("第二段过程组内容不符：%+v", second.Blocks)
	}
	if got := TranscriptRowIndex(rows, "x2"); got != 3 {
		t.Fatalf("工具块应映射到过程组行：%d", got)
	}
	if got := TranscriptRowIndex(rows, "a2"); got != 4 {
		t.Fatalf("回复块行号不符：%d", got)
	}
	if got := TranscriptRowIndex(rows, "missing"); got != -1 {
		t.Fatalf("未知块应返回 -1：%d", got)
	}
}

func TestTranscriptRowsInitialAssistant(t *testing.T) {
	rows := TranscriptRows([]domain.Block{
		{ID: "t1", Kind: domain.BlockThinking, Text: "思考"},
		{ID: "a1", Kind: domain.BlockAssistant, Text: "回复"},
	})
	if len(rows) != 2 || rows[0].Kind != RowProcess || rows[1].Kind != RowAssistant {
		t.Fatalf("首轮无用户消息时应保留过程与回复：%+v", rows)
	}
}
