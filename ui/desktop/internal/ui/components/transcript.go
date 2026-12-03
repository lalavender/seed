package components

import (
	"strings"

	"seed-desktop/internal/domain"
)

// TranscriptRowKind 是转录行的类型。
type TranscriptRowKind int

const (
	// RowUser 是用户消息。
	RowUser TranscriptRowKind = iota
	// RowProcess 聚合一整轮的思考与工具调用。
	RowProcess
	// RowAssistant 是助手回复正文。
	RowAssistant
	// RowNotice 是系统提示。
	RowNotice
	// RowError 是错误提示。
	RowError
)

// TranscriptRow 是转录中的一行；Process 行用 Blocks 保存折叠的思考与工具块。
type TranscriptRow struct {
	ID     string
	Kind   TranscriptRowKind
	Block  domain.Block
	Blocks []domain.Block
}

// TranscriptRows 把块列表投影为行：连续的思考与工具块折叠为一组，
// 其余块保持原有顺序和位置，回复不会被搬到折叠组之前或之后。
func TranscriptRows(blocks []domain.Block) []TranscriptRow {
	rows := make([]TranscriptRow, 0, len(blocks))
	process := make([]domain.Block, 0, 8)
	flush := func() {
		if len(process) == 0 {
			return
		}
		rows = append(rows, TranscriptRow{
			ID:     "process:" + process[0].ID,
			Kind:   RowProcess,
			Blocks: process,
		})
		process = make([]domain.Block, 0, 8)
	}
	for _, block := range blocks {
		switch block.Kind {
		case domain.BlockThinking, domain.BlockTool:
			process = append(process, block)
		case domain.BlockUser:
			flush()
			rows = append(rows, TranscriptRow{ID: block.ID, Kind: RowUser, Block: block})
		case domain.BlockAssistant:
			if strings.TrimSpace(block.Text) == "" {
				continue
			}
			flush()
			rows = append(rows, TranscriptRow{ID: block.ID, Kind: RowAssistant, Block: block})
		case domain.BlockNotice:
			flush()
			rows = append(rows, TranscriptRow{ID: block.ID, Kind: RowNotice, Block: block})
		case domain.BlockError:
			flush()
			rows = append(rows, TranscriptRow{ID: block.ID, Kind: RowError, Block: block})
		}
	}
	flush()
	return rows
}

// TranscriptRowIndex 返回块所属行的下标；思考与工具块返回其折叠组所在行。
func TranscriptRowIndex(rows []TranscriptRow, blockID string) int {
	for i, row := range rows {
		if row.Block.ID == blockID {
			return i
		}
		for _, block := range row.Blocks {
			if block.ID == blockID {
				return i
			}
		}
	}
	return -1
}
