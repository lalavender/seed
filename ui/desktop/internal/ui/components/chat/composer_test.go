package chat

import (
	"fmt"
	"image"
	"testing"
	"time"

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
	m := components.Model{Current: components.SessionView{Draft: draftPtr("/"), Cursor: 1, Commands: commands}}
	setDraft := func(value string) {
		m.Current.Draft = draftPtr(value)
		m.Current.Cursor = len([]rune(value))
	}
	if got := slashMatches(m); len(got) != 3 {
		t.Fatalf("斜杠应返回全部命令：%v", got)
	}
	setDraft("/re")
	if got := slashMatches(m); len(got) != 1 || got[0].Name != "review" {
		t.Fatalf("前缀过滤不符：%v", got)
	}
	setDraft("/re 参数")
	if got := slashMatches(m); got != nil {
		t.Fatalf("带参数时应隐藏候选：%v", got)
	}
	setDraft("普通文本")
	if got := slashMatches(m); got != nil {
		t.Fatalf("非斜杠输入不应显示候选：%v", got)
	}
	setDraft("帮我总结 /re")
	if got := slashMatches(m); len(got) != 1 || got[0].Name != "review" {
		t.Fatalf("内容后的斜杠应触发候选：%v", got)
	}
	setDraft("帮我总结 /re 参数")
	if got := slashMatches(m); got != nil {
		t.Fatalf("内容后的带参数斜杠应隐藏候选：%v", got)
	}
	setDraft("http://")
	if got := slashMatches(m); got != nil {
		t.Fatalf("URL 中的斜杠不应触发候选：%v", got)
	}
}

// bluePixels 统计输入区里命令色（偏蓝）的像素数；当前调色板其余颜色都不偏蓝。
func bluePixels(img *image.RGBA) int {
	count := 0
	bounds := img.Bounds()
	for y := bounds.Min.Y; y < bounds.Max.Y; y++ {
		for x := bounds.Min.X; x < bounds.Max.X; x++ {
			pixel := img.RGBAAt(x, y)
			if int(pixel.B)-int(pixel.R) > 30 && int(pixel.B)-int(pixel.G) > 12 && pixel.B > 120 {
				count++
			}
		}
	}
	return count
}

// 已识别的斜杠命令在输入框里着色，拼错的名字不着色。
func TestComposerColorsRecognizedCommand(t *testing.T) {
	commands := []session.Command{{Name: "poteto-mode"}, {Name: "model"}}
	render := func(draft string) *image.RGBA {
		value := draft
		m := components.Model{
			Palette:     components.NewPalette(myui.DarkTheme()),
			ModelLabels: []string{"模型"},
			Current:     components.SessionView{Draft: &value, Commands: commands},
		}
		tt := myui.NewTester(func(c *myui.Context) { Composer(c, m) }, 800, 300)
		tt.SetDark(true)
		tt.Frame()
		return tt.Image()
	}
	if got := bluePixels(render("/poteto-mode 修一下")); got < 20 {
		t.Fatalf("已识别命令应着色，蓝色像素 = %d", got)
	}
	if got := bluePixels(render("/nope 修一下")); got != 0 {
		t.Fatalf("未识别命令不应着色，蓝色像素 = %d", got)
	}
	if got := bluePixels(render("/poteto 修一下")); got != 0 {
		t.Fatalf("未补全的命令不应着色，蓝色像素 = %d", got)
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
		t.Fatalf("输入框不应再有语音输入按钮：%v", tt.Texts())
	}
	if _, ok := tt.Find("添加图片"); !ok {
		t.Fatalf("紧凑模式也应显示图片按钮：%v", tt.Texts())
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
	if _, ok := tt.Find("语音输入"); ok {
		t.Fatalf("输入框不应再有语音输入按钮：%v", tt.Texts())
	}
	if _, ok := tt.Find("添加图片"); !ok {
		t.Fatalf("常规模式应显示图片按钮：%v", tt.Texts())
	}
}

func TestComposerEnterSendsWithoutMention(t *testing.T) {
	draft := "hello"
	sent := ""
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current:     components.SessionView{Draft: &draft},
		Actions:     components.Actions{Send: func(text string) { sent = text }},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 400)
	tt.Key(0, myui.KeyEnter)
	if sent != "hello" || draft != "" {
		t.Fatalf("无候选时应发送并清空：sent=%q draft=%q", sent, draft)
	}
}

func TestComposerMentionKeys(t *testing.T) {
	draft := "@co"
	moves := []int{}
	dismissed := ""
	picked := ""
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			Draft: &draft,
			Mention: &components.MentionView{
				Rows: []components.MentionRow{
					{Name: "composer.go", Path: "ui/composer.go", Detail: "ui"},
					{Name: "components/", Path: "ui/components", Detail: "ui", Dir: true},
				},
				List: &myui.ListState{},
			},
		},
		Actions: components.Actions{
			MoveMention:    func(text string, delta int) { moves = append(moves, delta) },
			DismissMention: func(text string) { dismissed = text },
			PickMention: func(text string, index int) string {
				picked = text
				if index != -1 {
					t.Fatalf("键盘插入应使用当前选中项：%d", index)
				}
				return "@ui/composer.go "
			},
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 500)
	tt.Key(0, myui.KeyDown)
	tt.Key(0, myui.KeyUp)
	if len(moves) != 2 || moves[0] != 1 || moves[1] != -1 {
		t.Fatalf("方向键应移动候选：%v", moves)
	}
	tt.Key(0, myui.KeyEscape)
	if dismissed != "@co" {
		t.Fatalf("Esc 应关闭当前查询：%q", dismissed)
	}
	tt.Key(0, myui.KeyTab)
	if picked != "@co" || draft != "@ui/composer.go " {
		t.Fatalf("Tab 应插入候选：picked=%q draft=%q", picked, draft)
	}
}

func TestMentionListScrolls(t *testing.T) {
	draft := "@"
	rows := make([]components.MentionRow, 20)
	for i := range rows {
		name := fmt.Sprintf("file-%02d.go", i)
		rows[i] = components.MentionRow{Name: name, Path: "src/" + name, Detail: "src"}
	}
	selected := 0
	list := &myui.ListState{}
	move := func(_ string, delta int) {
		selected = min(max(selected+delta, 0), len(rows)-1)
		list.ScrollIntoView(selected)
	}
	model := func() components.Model {
		return components.Model{
			Palette:     components.NewPalette(myui.LightTheme()),
			ModelLabels: []string{"模型"},
			Current: components.SessionView{
				Draft:   &draft,
				Mention: &components.MentionView{Rows: rows, Selected: selected, List: list},
			},
			Actions: components.Actions{MoveMention: move},
		}
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, model())
	}, 800, 600)
	for range 18 {
		tt.Key(0, myui.KeyDown)
	}
	if !tt.HasText("file-18.go") || tt.HasText("file-00.go") {
		t.Fatalf("方向键选择应滚到可见行：%v", tt.Texts())
	}
	rect, ok := tt.Find("file-18.go")
	if !ok {
		t.Fatal("找不到选中的候选行")
	}
	tt.Move(rect.X+10, rect.Y+10)
	for range 10 {
		tt.Wheel(rect.X+10, rect.Y+10, 0, 100)
		tt.Advance(time.Second)
	}
	if !tt.HasText("file-19.go") {
		t.Fatalf("鼠标滚轮应继续滚动候选：%v", tt.Texts())
	}
}

func TestComposerCmdEnterSteersQueued(t *testing.T) {
	draft := ""
	steered := 0
	sent := ""
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current:     components.SessionView{Draft: &draft, Busy: true},
		Actions: components.Actions{
			Send:        func(text string) { sent = text },
			SteerQueued: func() { steered++ },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 400)
	tt.Key(myui.Cmd, myui.KeyEnter)
	if steered != 1 || sent != "" {
		t.Fatalf("Cmd/Ctrl+Enter 应插话发送排队消息：steered=%d sent=%q", steered, sent)
	}
}

func TestComposerQueuedStrip(t *testing.T) {
	draft := ""
	edited, removed, sent := -1, -1, -1
	steered := 0
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			Draft: &draft,
			Busy:  true,
			Queued: []components.QueuedMessage{
				{Text: "第一条", ImageCount: 2},
				{Text: ""},
			},
		},
		Actions: components.Actions{
			SteerQueued:  func() { steered++ },
			EditQueued:   func(index int) { edited = index },
			RemoveQueued: func(index int) { removed = index },
			SendQueued:   func(index int) { sent = index },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 500)
	if !tt.HasText("第一条") || !tt.HasText("2 图") || !tt.HasText("图片消息") {
		t.Fatalf("排队条应显示文本与图片数：%v", tt.Texts())
	}
	if err := tt.Click("编辑排队消息"); err != nil {
		t.Fatalf("点击编辑：%v", err)
	}
	if edited != 0 {
		t.Fatalf("编辑应作用于第一条：%d", edited)
	}
	if err := tt.Click("删除排队消息"); err != nil {
		t.Fatalf("点击删除：%v", err)
	}
	if removed != 0 {
		t.Fatalf("删除应作用于第一条：%d", removed)
	}
	if err := tt.Click("立即插话发送"); err != nil {
		t.Fatalf("点击立即发送：%v", err)
	}
	if sent != 0 {
		t.Fatalf("立即发送应作用于第一条：%d", sent)
	}
	if steered != 0 {
		t.Fatalf("回车提示不应触发发送：%d", steered)
	}
}

func TestComposerStoppingKeepsDraft(t *testing.T) {
	draft := "停止后的补充"
	sent := ""
	steered := 0
	sentQueued := -1
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			Draft:    &draft,
			Busy:     true,
			Stopping: true,
			Queued:   []components.QueuedMessage{{Text: "排队中"}},
		},
		Actions: components.Actions{
			Send:        func(text string) { sent = text },
			SteerQueued: func() { steered++ },
			SendQueued:  func(index int) { sentQueued = index },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 400)
	tt.Key(0, myui.KeyEnter)
	tt.Key(myui.Cmd, myui.KeyEnter)
	if sent != "" || steered != 0 {
		t.Fatalf("停止中不应提交：sent=%q steered=%d", sent, steered)
	}
	if draft != "停止后的补充" {
		t.Fatalf("停止中应保留草稿：%q", draft)
	}
	tt.Key(myui.Shift, myui.KeyEnter)
	if draft != "停止后的补充\n" {
		t.Fatalf("停止中 Shift+Enter 应换行：%q", draft)
	}
	if err := tt.Click("立即插话发送"); err != nil {
		t.Fatalf("点击立即发送：%v", err)
	}
	if sentQueued != -1 {
		t.Fatalf("停止中排队消息不应发送：%d", sentQueued)
	}
}

func TestMentionPaletteRendersRows(t *testing.T) {
	draft := "@co"
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			Draft: &draft,
			Mention: &components.MentionView{
				Rows: []components.MentionRow{
					{Name: "composer.go", Path: "ui/composer.go", Detail: "ui"},
				},
				List: &myui.ListState{},
			},
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 500)
	if !tt.HasText("composer.go") || !tt.HasText("ui") {
		t.Fatalf("候选弹层应显示名称与目录：%v", tt.Texts())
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

func slashModel(draft *string, commands []session.Command, selected *int, list *myui.ListState, actions components.Actions) components.Model {
	cursor := 0
	if draft != nil {
		cursor = len([]rune(*draft))
	}
	return components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			Draft:    draft,
			Cursor:   cursor,
			Commands: commands,
			Slash:    &components.SlashView{Selected: selected, List: list},
		},
		Actions: actions,
	}
}

func TestComposerSlashKeys(t *testing.T) {
	draft := "/"
	commands := []session.Command{{Name: "compact"}, {Name: "session"}, {Name: "review"}}
	selected := 0
	list := &myui.ListState{}
	moved := []int{}
	picked := 0
	m := slashModel(&draft, commands, &selected, list, components.Actions{
		EnsureCommands: func() {},
		MoveSlash: func(_ string, delta int) {
			moved = append(moved, delta)
			selected = min(max(selected+delta, 0), len(commands)-1)
			list.ScrollIntoView(selected)
		},
		PickSlash: func(string) string {
			picked++
			draft = "/" + commands[selected].Name + " "
			return draft
		},
	})
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 500)
	tt.Key(0, myui.KeyDown)
	tt.Key(0, myui.KeyUp)
	if len(moved) != 2 || moved[0] != 1 || moved[1] != -1 {
		t.Fatalf("方向键应移动斜杠候选：%v", moved)
	}
	tt.Key(0, myui.KeyTab)
	if picked != 1 || draft != "/compact " {
		t.Fatalf("Tab 应补全选中命令：picked=%d draft=%q", picked, draft)
	}
}

func TestComposerSlashEnterCompletes(t *testing.T) {
	draft := "/"
	commands := []session.Command{{Name: "compact"}, {Name: "session"}}
	selected := 1
	sent := ""
	m := slashModel(&draft, commands, &selected, &myui.ListState{}, components.Actions{
		EnsureCommands: func() {},
		PickSlash: func(string) string {
			return "/" + commands[selected].Name + " "
		},
		Send: func(text string) { sent = text },
	})
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 500)
	tt.Key(0, myui.KeyEnter)
	if sent != "" || draft != "/session " {
		t.Fatalf("Enter 只应补全选中命令：sent=%q draft=%q", sent, draft)
	}
	m.Current.Cursor = len([]rune(draft))
	tt.Frame()
	tt.Key(0, myui.KeyEnter)
	if sent != "/session " || draft != "" {
		t.Fatalf("再次 Enter 应发送补全后的命令：sent=%q draft=%q", sent, draft)
	}
}

func TestComposerSlashEscapeDismisses(t *testing.T) {
	draft := "/"
	commands := []session.Command{{Name: "compact"}}
	selected := 0
	dismissed := ""
	m := slashModel(&draft, commands, &selected, &myui.ListState{}, components.Actions{
		EnsureCommands: func() {},
		DismissSlash:   func(text string) { dismissed = text },
	})
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 500)
	tt.Key(0, myui.KeyEscape)
	if dismissed != "/" {
		t.Fatalf("Esc 应关闭斜杠候选：%q", dismissed)
	}
}

func TestSlashPaletteRendersSelectedRow(t *testing.T) {
	draft := "/"
	commands := []session.Command{
		{Name: "compact", Description: "压缩上下文", Source: "builtin"},
		{Name: "session", Description: "会话信息", Source: "builtin"},
	}
	selected := 1
	m := slashModel(&draft, commands, &selected, &myui.ListState{}, components.Actions{})
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 500)
	if !tt.HasText("compact") || !tt.HasText("压缩上下文") || !tt.HasText("/session") {
		t.Fatalf("斜杠候选未渲染：%v", tt.Texts())
	}
	if !tt.HasText("2 项") {
		t.Fatalf("斜杠提示未渲染：%v", tt.Texts())
	}
}

func TestComposerHistoryKeys(t *testing.T) {
	draft := ""
	calls := []int{}
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current:     components.SessionView{Draft: &draft},
		Actions: components.Actions{
			History: func(_ string, delta int, _ bool) (string, bool) {
				calls = append(calls, delta)
				if delta < 0 {
					return "旧问题", true
				}
				return "", true
			},
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 400)
	tt.Key(0, myui.KeyUp)
	if draft != "旧问题" {
		t.Fatalf("上翻应填入历史：%q", draft)
	}
	tt.Key(0, myui.KeyDown)
	if draft != "" {
		t.Fatalf("下翻应恢复草稿：%q", draft)
	}
	if len(calls) != 2 || calls[0] != -1 || calls[1] != 1 {
		t.Fatalf("历史方向不符：%v", calls)
	}
}

func TestComposerImageStripAndRemove(t *testing.T) {
	draft := ""
	removed := -1
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			Draft:  &draft,
			Images: []components.PendingImage{{Name: "a.png"}},
		},
		Actions: components.Actions{
			RemoveImage: func(index int) { removed = index },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 500)
	if !tt.HasText("a.png") {
		t.Fatalf("待发送图片未显示：%v", tt.Texts())
	}
	if err := tt.Click("移除图片"); err != nil {
		t.Fatalf("点击移除图片：%v", err)
	}
	if removed != 0 {
		t.Fatalf("移除下标不符：%d", removed)
	}
}

func TestComposerImageEnablesSend(t *testing.T) {
	draft := ""
	sent := ""
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			Draft:  &draft,
			Images: []components.PendingImage{{Name: "a.png"}},
		},
		Actions: components.Actions{
			Send: func(text string) { sent = text },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 500)
	if err := tt.Click("发送"); err != nil {
		t.Fatalf("有图片时发送按钮应可用：%v", err)
	}
	if sent != "" {
		t.Fatalf("图片-only 发送应传空文本：%q", sent)
	}
}

func TestComposerLatestButtonAboveInput(t *testing.T) {
	draft := ""
	jumped := 0
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current:     components.SessionView{Draft: &draft, Latest: true},
		Actions:     components.Actions{JumpLatest: func() { jumped++ }},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 500)
	latest, ok := tt.Find("回到最新")
	if !ok {
		t.Fatalf("离开末尾时应显示回到最新：%v", tt.Texts())
	}
	send, ok := tt.Find("发送")
	if !ok {
		t.Fatalf("找不到发送按钮：%v", tt.Texts())
	}
	if latest.Y >= send.Y {
		t.Fatalf("回到最新应在输入框上方：latest=%+v send=%+v", latest, send)
	}
	if center := latest.X + latest.W/2; center < 390 || center > 410 {
		t.Fatalf("回到最新应水平居中：center=%v rect=%+v", center, latest)
	}
	if err := tt.Click("回到最新"); err != nil {
		t.Fatalf("点击回到最新：%v", err)
	}
	if jumped != 1 {
		t.Fatalf("回到最新点击次数 = %d", jumped)
	}

	m.Current.Latest = false
	tt = myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 500)
	if _, ok := tt.Find("回到最新"); ok {
		t.Fatalf("已在末尾时不应显示回到最新：%v", tt.Texts())
	}
}

func TestComposerQueuedStripHintWhenOverflow(t *testing.T) {
	draft := ""
	queued := make([]components.QueuedMessage, 6)
	for i := range queued {
		queued[i] = components.QueuedMessage{Text: fmt.Sprintf("第 %d 条", i+1)}
	}
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			Draft:  &draft,
			Busy:   true,
			Queued: queued,
			Queue:  &myui.ListState{},
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, m)
	}, 800, 500)
	if !tt.HasText("共 6 条 · 滚轮查看") {
		t.Fatalf("超过一屏时应提示滚动查看：%v", tt.Texts())
	}
}

// 输入框已有内容、光标移到开头后输入斜杠，候选仍应出现。
func TestComposerSlashAtCursorWithContent(t *testing.T) {
	draft := "hello"
	cursor := 0
	commands := []session.Command{{Name: "review", Description: "审查改动"}}
	selected := 0
	model := func() components.Model {
		return components.Model{
			Palette:     components.NewPalette(myui.LightTheme()),
			ModelLabels: []string{"模型"},
			Current: components.SessionView{
				Draft:    &draft,
				Cursor:   cursor,
				Commands: commands,
				Slash:    &components.SlashView{Selected: &selected, List: &myui.ListState{}},
			},
			Actions: components.Actions{
				EnsureCommands: func() {},
				SetCursor:      func(pos int) { cursor = pos },
			},
		}
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, model())
	}, 800, 500)
	tt.Key(0, myui.KeyHome)
	tt.Frame()
	tt.Type("/")
	tt.Frame()
	tt.Frame()
	if !tt.HasText("review") {
		t.Fatalf("光标在开头斜杠后应显示候选：%v", tt.Texts())
	}
}

// 输入框已有内容、光标在末尾输入斜杠，候选仍应出现。
func TestComposerSlashAfterContentAtEnd(t *testing.T) {
	draft := "hello"
	cursor := len([]rune(draft))
	commands := []session.Command{{Name: "review", Description: "审查改动"}}
	selected := 0
	model := func() components.Model {
		return components.Model{
			Palette:     components.NewPalette(myui.LightTheme()),
			ModelLabels: []string{"模型"},
			Current: components.SessionView{
				Draft:    &draft,
				Cursor:   cursor,
				Commands: commands,
				Slash:    &components.SlashView{Selected: &selected, List: &myui.ListState{}},
			},
			Actions: components.Actions{
				EnsureCommands: func() {},
				SetCursor:      func(pos int) { cursor = pos },
			},
		}
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Composer(c, model())
	}, 800, 500)
	tt.Type("/")
	tt.Frame()
	tt.Frame()
	if !tt.HasText("review") {
		t.Fatalf("末尾斜杠应显示候选：%v", tt.Texts())
	}
}
