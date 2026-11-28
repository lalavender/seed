package ui

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"

	myui "github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/markdown"

	"seed-desktop/internal/config"
	"seed-desktop/internal/domain"
	"seed-desktop/internal/fonts"
	"seed-desktop/internal/session"
	panelui "seed-desktop/internal/ui/components/panel"
)

var perfFontsOnce sync.Once

func perfBlocks(n int, size int) []domain.Block {
	blocks := make([]domain.Block, 0, n)
	text := strings.Repeat("性能测试的正文内容 line of text. ", size/40+1)
	for i := 0; i < n; i++ {
		id := fmt.Sprintf("b%d", i+1)
		switch i % 5 {
		case 0:
			blocks = append(blocks, domain.Block{ID: id, Kind: domain.BlockUser, Text: "问题 " + text[:80]})
		case 1:
			blocks = append(blocks, domain.Block{ID: id, Kind: domain.BlockAssistant, Text: text[:size]})
		case 2:
			blocks = append(blocks, domain.Block{ID: id, Kind: domain.BlockThinking, Text: text[:size/2]})
		case 3:
			blocks = append(blocks, domain.Block{ID: id, Kind: domain.BlockTool, ToolName: "bash", ToolCallID: id, ToolArgs: "go test ./...", ToolOutput: text[:size/3], Tool: domain.ToolCompleted})
		case 4:
			blocks = append(blocks, domain.Block{ID: id, Kind: domain.BlockNotice, Text: "系统提示"})
		}
	}
	return blocks
}

func perfApp(blocks []domain.Block, chats int, workspaces int) *app {
	a := newApp(Options{Workspace: "/tmp/perf"}, config.Store{})
	a.pending = nil
	a.side.Workspaces = nil
	for w := 0; w < workspaces; w++ {
		a.rememberWorkspace(fmt.Sprintf("/tmp/perf/ws%d", w))
	}
	if chats == 0 {
		chats = 1
	}
	models := []session.Model{{Provider: "p", ID: "m", Name: "Model"}}
	for i := 0; i < chats; i++ {
		ws := fmt.Sprintf("/tmp/perf/ws%d", i%workspaces)
		c := newChat(fmt.Sprintf("s%d", i), fmt.Sprintf("会话 %d：%s", i, strings.Repeat("标题", i%8+1)), ws, 0, false)
		c.models = models
		c.state = domain.SessionState{Stream: domain.StreamIdle, Blocks: blocks}
		c.title = fmt.Sprintf("会话 %d", i)
		if i == 0 && len(blocks) > 0 {
			c.state.Title = ""
		}
		a.chats = append(a.chats, c)
	}
	a.selected = a.chats[0].id
	return a
}

func perfTester(b *testing.B, a *app) (*myui.Tester, *int64) {
	b.Helper()
	perfFontsOnce.Do(func() {
		if err := fonts.Register(); err != nil {
			b.Fatalf("注册字体：%v", err)
		}
	})
	var frames int64
	view := func(c *myui.Context) {
		atomic.AddInt64(&frames, 1)
		a.layout(c)
	}
	tt := myui.NewTesterWith(view, 1180, 780, myui.TesterOptions{Preferences: myui.Preferences{ReduceMotion: true}})
	tt.SetScale(2)
	for range 2 {
		tt.Frame()
	}
	return tt, &frames
}

func perfFrameBench(b *testing.B, a *app) {
	tt, frames := perfTester(b, a)
	atomic.StoreInt64(frames, 0)
	b.ReportAllocs()
	b.ResetTimer()
	for b.Loop() {
		tt.Frame()
	}
	b.ReportMetric(float64(atomic.LoadInt64(frames))/float64(b.N), "ui-frames/op")
}

func BenchmarkPerfEmptyDraft(b *testing.B) {
	perfFrameBench(b, perfApp(nil, 1, 1))
}

func BenchmarkPerfChat200(b *testing.B) {
	perfFrameBench(b, perfApp(perfBlocks(200, 300), 1, 1))
}

func BenchmarkPerfChat2000(b *testing.B) {
	perfFrameBench(b, perfApp(perfBlocks(2000, 300), 1, 1))
}

func BenchmarkPerfSidebar50(b *testing.B) {
	perfFrameBench(b, perfApp(nil, 50, 5))
}

func BenchmarkPerfSidebar300(b *testing.B) {
	perfFrameBench(b, perfApp(nil, 300, 10))
}

func BenchmarkPerfSidebar1000(b *testing.B) {
	perfFrameBench(b, perfApp(nil, 1000, 20))
}

func BenchmarkPerfStreaming(b *testing.B) {
	a := perfApp(nil, 1, 1)
	c := a.chats[0]
	c.models = []session.Model{{Provider: "p", ID: "m", Name: "Model"}}
	body := strings.Repeat("段落 **加粗** 与 `code` 以及列表项\n- item one\n- item two\n\n", 400)
	block := domain.Block{ID: "b1", Kind: domain.BlockAssistant, Text: "", Streaming: true}
	c.state = domain.SessionState{Stream: domain.StreamStreaming, Blocks: []domain.Block{block}}
	c.state.ThinkingLevel = "medium"
	a.md.Reveal = &markdown.Reveal{Unit: markdown.AtOnce}
	tt, frames := perfTester(b, a)
	n := 0
	atomic.StoreInt64(frames, 0)
	b.ReportAllocs()
	b.ResetTimer()
	for b.Loop() {
		n += 64
		if n > len(body) {
			n = 64
		}
		c.state.Blocks[0].Text = body[:n]
		tt.Frame()
	}
	b.ReportMetric(float64(atomic.LoadInt64(frames))/float64(b.N), "ui-frames/op")
}

func BenchmarkPerfProjects1000(b *testing.B) {
	a := perfApp(nil, 1000, 20)
	b.ReportAllocs()
	b.ResetTimer()
	for b.Loop() {
		_, _ = a.projects()
	}
}

func BenchmarkPerfSettings(b *testing.B) {
	a := perfApp(nil, 1, 1)
	a.settings.OpenPage()
	perfFrameBench(b, a)
}

func BenchmarkPerfPlugins(b *testing.B) {
	a := perfApp(nil, 1, 1)
	a.plugins.OpenPage()
	perfFrameBench(b, a)
}

func paneluiShowFiles(s *panelui.State, a *app) { panelui.ShowFiles(s, a) }

func BenchmarkPerfPanelFiles500(b *testing.B) {
	dir := b.TempDir()
	for i := 0; i < 500; i++ {
		name := filepath.Join(dir, fmt.Sprintf("file-%03d.go", i))
		if err := os.WriteFile(name, []byte("package x\n"), 0o644); err != nil {
			b.Fatal(err)
		}
	}
	a := perfApp(nil, 1, 1)
	a.chats[0].workspace = dir
	a.side.Workspaces = []string{dir}
	paneluiShowFiles(&a.chats[0].panel, a)
	perfFrameBench(b, a)
}
