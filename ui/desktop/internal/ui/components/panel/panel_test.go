package panel

import (
	"image/color"
	"testing"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/editor"
)

func TestPanelHomeCards(t *testing.T) {
	files, terminal := 0, 0
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{Panel: &components.PanelView{Home: true}},
		Actions: components.Actions{
			ShowPanelFiles: func() { files++ },
			OpenTerminal:   func() { terminal++ },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		myui.Row(c).Fill().Children(func() {
			myui.Box(c).Grow(1)
			Splitter(c, m)
			View(c, m)
		})
	}, 320, 500)
	if !tt.HasText("工作区文件") || !tt.HasText("新建终端") {
		t.Fatalf("入口卡片未显示：%v", tt.Texts())
	}
	// 面板是独立卡片：内部为侧栏底色，与主卡之间由拖动条留出间隙。
	sidebar := myui.Hex("#E9EDC9")
	isSidebar := func(got color.RGBA) bool {
		return got.R == sidebar.R && got.G == sidebar.G && got.B == sidebar.B && got.A == 255
	}
	if got := tt.Image().RGBAAt(150, 480); !isSidebar(got) {
		t.Fatalf("面板底色应为侧栏色：%+v", got)
	}
	// 主卡占位后是 5px 拖动条（间隙），随后是面板。
	if got := tt.Image().RGBAAt(37, 480); isSidebar(got) {
		t.Fatalf("面板左侧应留出间隙：%+v", got)
	}
	if err := tt.Click("工作区文件 浏览会话工作区的文件"); err != nil {
		t.Fatalf("点击文件入口：%v", err)
	}
	if files != 1 {
		t.Fatalf("文件入口点击 = %d，期望 1", files)
	}
	if err := tt.Click("新建终端 在会话工作区运行命令"); err != nil {
		t.Fatalf("点击终端入口：%v", err)
	}
	if terminal != 1 {
		t.Fatalf("终端入口点击 = %d，期望 1", terminal)
	}
}

func TestPanelFilePreview(t *testing.T) {
	back := 0
	st := &editor.State{Buffer: editor.NewBuffer("package main\n\nfunc main() {}\n"), ReadOnly: true}
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{Panel: &components.PanelView{
			File:     true,
			FileName: "main.go",
			FilePath: "/w/main.go",
			Editor:   st,
		}},
		Actions: components.Actions{
			ShowPanelFiles: func() { back++ },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		myui.Row(c).Fill().Children(func() {
			myui.Box(c).Grow(1)
			Splitter(c, m)
			View(c, m)
		})
	}, 320, 500)
	if !tt.HasText("main.go") {
		t.Fatalf("表头应显示文件名：%v", tt.Texts())
	}
	if err := tt.Click("返回文件列表"); err != nil {
		t.Fatalf("点击返回：%v", err)
	}
	if back != 1 {
		t.Fatalf("返回按钮点击 = %d，期望 1", back)
	}
}

func TestPanelSearchField(t *testing.T) {
	query := "main"
	selected := 0
	opened := ""
	var list myui.ListState
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{Panel: &components.PanelView{
			Search:       &query,
			SearchActive: true,
			SearchLimit:  80,
			Selected:     &selected,
			Rows: []components.PanelRow{
				{Name: "main.go", Path: "/w/cmd/main.go", Detail: "cmd"},
				{Name: "main_test.go", Path: "/w/cmd/main_test.go", Detail: "cmd"},
				{Name: "domain.go", Path: "/w/domain.go"},
			},
			List: &list,
		}},
		Actions: components.Actions{
			OpenPanelFile: func(path string) { opened = path },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		View(c, m)
	}, 320, 500)
	if !tt.HasText("main.go") || !tt.HasText("cmd") {
		t.Fatalf("搜索结果应显示文件名与相对路径：%v", tt.Texts())
	}
	// 上下键移动选择，回车打开选中项。
	tt.Key(0, myui.KeyDown)
	tt.Key(0, myui.KeyDown)
	if selected != 2 {
		t.Fatalf("两次下移后选中 = %d，期望 2", selected)
	}
	tt.Key(0, myui.KeyDown)
	if selected != 2 {
		t.Fatalf("下移应停在下边界：%d", selected)
	}
	tt.Key(0, myui.KeyUp)
	if selected != 1 {
		t.Fatalf("上移后选中 = %d，期望 1", selected)
	}
	tt.Key(0, myui.KeyEnter)
	if opened != "/w/cmd/main_test.go" {
		t.Fatalf("回车打开 = %q，期望 main_test.go", opened)
	}
	if err := tt.Click("/w/domain.go"); err != nil {
		t.Fatalf("点击结果：%v", err)
	}
	if opened != "/w/domain.go" {
		t.Fatalf("点击打开 = %q", opened)
	}
	if err := tt.Click("清除搜索"); err != nil {
		t.Fatalf("点击清除：%v", err)
	}
	if query != "" {
		t.Fatalf("清除后查询应为空：%q", query)
	}
}

func TestPanelSplitterDrag(t *testing.T) {
	deltas := make([]float32, 0, 1)
	ended := 0
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{Panel: &components.PanelView{Home: true}},
		Actions: components.Actions{
			ResizePanel:    func(delta float32) { deltas = append(deltas, delta) },
			EndPanelResize: func() { ended++ },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		Splitter(c, m)
	}, 200, 400)
	tt.Press(2, 200)
	tt.Move(20, 200)
	tt.Release(20, 200)
	total := float32(0)
	for _, delta := range deltas {
		total += delta
	}
	// 向右拖动 18px：面板应收窄 18px。
	if total != -18 {
		t.Fatalf("拖动增量合计 = %v，期望 -18", total)
	}
	if ended != 1 {
		t.Fatalf("松手应触发保存：%d", ended)
	}
}

func TestPanelFileRowsClick(t *testing.T) {
	var toggled, opened string
	var list myui.ListState
	m := components.Model{
		Palette: components.NewPalette(myui.LightTheme()),
		Current: components.SessionView{
			Workspace: "/w",
			Panel: &components.PanelView{
				Rows: []components.PanelRow{
					{Name: "docs", Path: "/w/docs", Dir: true, Expanded: true},
					{Name: "a.md", Path: "/w/docs/a.md", Depth: 1},
					{Name: "b.txt", Path: "/w/b.txt"},
				},
				List: &list,
			},
		},
		Actions: components.Actions{
			TogglePanelDir: func(path string) { toggled = path },
			OpenPanelFile:  func(path string) { opened = path },
		},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		View(c, m)
	}, 320, 500)
	if !tt.HasText("a.md") || !tt.HasText("b.txt") {
		t.Fatalf("文件行未显示：%v", tt.Texts())
	}
	if err := tt.Click("/w/docs"); err != nil {
		t.Fatalf("点击目录：%v", err)
	}
	if toggled != "/w/docs" {
		t.Fatalf("目录点击 = %q，期望 /w/docs", toggled)
	}
	if err := tt.Click("/w/docs/a.md"); err != nil {
		t.Fatalf("点击文件：%v", err)
	}
	if opened != "/w/docs/a.md" {
		t.Fatalf("文件点击 = %q，期望 /w/docs/a.md", opened)
	}
}
