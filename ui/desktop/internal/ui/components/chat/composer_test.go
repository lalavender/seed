package chat

import (
	"testing"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/session"
)

func draftPtr(value string) *string { return &value }

func TestSlashMatches(t *testing.T) {
	commands := []session.Command{
		{Name: "review"},
		{Name: "skill:pdf"},
		{Name: "summarize"},
	}
	m := components.Model{Current: components.SessionView{Draft: draftPtr("/"), Commands: commands}}
	if got := slashMatches(m); len(got) != 3 {
		t.Fatalf("斜杠应返回全部命令：%v", got)
	}
	m.Current.Draft = draftPtr("/re")
	if got := slashMatches(m); len(got) != 1 || got[0].Name != "review" {
		t.Fatalf("前缀过滤不符：%v", got)
	}
	m.Current.Draft = draftPtr("/re 参数")
	if got := slashMatches(m); got != nil {
		t.Fatalf("带参数时应隐藏候选：%v", got)
	}
	m.Current.Draft = draftPtr("普通文本")
	if got := slashMatches(m); got != nil {
		t.Fatalf("非斜杠输入不应显示候选：%v", got)
	}
}

func TestComposerContextMeter(t *testing.T) {
	tokens, percent := 148000, 74.2
	draft := ""
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			Draft: &draft,
			Usage: session.ContextUsage{Tokens: &tokens, Window: 200000, Percent: &percent},
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 400)
	if !tt.HasText("74%") {
		t.Fatalf("状态行应显示真实百分比：%v", tt.Texts())
	}
}

func TestComposerContextMeterUnknown(t *testing.T) {
	draft := ""
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			Draft: &draft,
			Usage: session.ContextUsage{Window: 200000},
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 400)
	if _, ok := tt.Find("?"); !ok {
		t.Fatalf("压缩后未知用量应显示问号：%v", tt.Texts())
	}
}

func TestFormatTokens(t *testing.T) {
	cases := map[int]string{
		0:       "0",
		999:     "999",
		1234:    "1.2k",
		148000:  "148k",
		999999:  "1000k",
		1500000: "1.5M",
	}
	for count, want := range cases {
		if got := formatTokens(count); got != want {
			t.Fatalf("formatTokens(%d) = %q，期望 %q", count, got, want)
		}
	}
}

func TestComposerCompact(t *testing.T) {
	draft := ""
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			Draft:         &draft,
			Compact:       true,
			ThinkingLevel: "off",
			Workspace:     "/w",
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 300, 300)
	if tt.HasText("OFF") {
		t.Fatalf("紧凑模式应隐藏思考滑杆：%v", tt.Texts())
	}
	if _, ok := tt.Find("语音输入"); ok {
		t.Fatalf("紧凑模式应隐藏麦克风：%v", tt.Texts())
	}
	if tt.HasText("本地") {
		t.Fatalf("紧凑模式应精简状态行：%v", tt.Texts())
	}
	if send, ok := tt.Find("发送"); !ok || send.X+send.W > 300 {
		t.Fatalf("紧凑模式发送按钮应完整可见：%+v", send)
	}

	m.Current.Compact = false
	tt = myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 400)
	if !tt.HasText("OFF") {
		t.Fatalf("常规模式应显示思考档位：%v", tt.Texts())
	}
	if _, ok := tt.Find("语音输入"); !ok {
		t.Fatalf("常规模式应显示麦克风：%v", tt.Texts())
	}
}

func TestComposerTurnShortcuts(t *testing.T) {
	draft := ""
	var previous, next, top, latest int
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current:     components.SessionView{Draft: &draft},
		Actions: components.Actions{
			PreviousTurn: func() { previous++ },
			NextTurn:     func() { next++ },
			JumpTop:      func() { top++ },
			JumpLatest:   func() { latest++ },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 400)
	tt.Key(myui.Cmd, myui.KeyUp)
	tt.Key(myui.Cmd, myui.KeyDown)
	tt.Key(myui.Cmd, myui.KeyHome)
	tt.Key(myui.Cmd, myui.KeyEnd)
	if previous != 1 || next != 1 || top != 1 || latest != 1 {
		t.Fatalf("快捷键计数不符：上=%d 下=%d 顶=%d 底=%d", previous, next, top, latest)
	}
}
