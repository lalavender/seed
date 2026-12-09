package chat

import (
	"strconv"
	"strings"
	"testing"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/ui/components"
)

func benchmarkDiff(b *testing.B, full bool) {
	lines := make([]string, 20000)
	for i := range lines {
		lines[i] = "+line " + strconv.Itoa(i)
	}
	block := domain.Block{
		ID:       "b1",
		Kind:     domain.BlockTool,
		ToolName: "edit",
		ToolDiff: strings.Join(lines, "\n"),
		Tool:     domain.ToolCompleted,
	}
	expanded := map[string]bool{"b1": true}
	if full {
		expanded["b1:diff"] = true
	}
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{Expanded: expanded},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		toolBlock(c, m, block)
	}, 800, 20000)
	tt.Frame()
	b.ResetTimer()
	for range b.N {
		tt.Frame()
	}
}

func BenchmarkDiffView20kPreview(b *testing.B) { benchmarkDiff(b, false) }
func BenchmarkDiffView20kFull(b *testing.B)    { benchmarkDiff(b, true) }
