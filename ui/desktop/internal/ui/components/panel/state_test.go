package panel

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// fakeHost 记录刷新与保存次数，并给出固定窗口尺寸。
type fakeHost struct {
	windowWidth int
	refreshes   int
	saves       int
}

func (h *fakeHost) Refresh()               { h.refreshes++ }
func (h *fakeHost) SaveConfig()            { h.saves++ }
func (h *fakeHost) WindowSize() (int, int) { return h.windowWidth, 780 }

func writeTestFile(t *testing.T, path, content string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestToggleAndViews(t *testing.T) {
	host := &fakeHost{}
	s := NewState()
	Toggle(&s, host)
	if !s.open || s.view != ViewHome {
		t.Fatalf("打开面板应停在功能入口：%+v", s)
	}
	ShowFiles(&s, host)
	if !s.open || s.view != ViewFiles {
		t.Fatalf("应切到文件视图：%+v", s)
	}
	ShowHome(&s, host)
	if !s.open || s.view != ViewHome {
		t.Fatalf("应回到功能入口：%+v", s)
	}
	Toggle(&s, host)
	if s.open {
		t.Fatal("再次切换应关闭面板")
	}
}

func TestFileRows(t *testing.T) {
	root := t.TempDir()
	for _, dir := range []string{"alpha", "beta"} {
		if err := os.MkdirAll(filepath.Join(root, dir), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	writeTestFile(t, filepath.Join(root, "alpha", "inner.txt"), "inner")
	writeTestFile(t, filepath.Join(root, "A.txt"), "a")
	writeTestFile(t, filepath.Join(root, "b.txt"), "b")

	host := &fakeHost{}
	s := NewState()
	ShowFiles(&s, host)
	rows := FileRows(&s, root)
	if len(rows) != 4 {
		t.Fatalf("根目录应有 4 行：%+v", rows)
	}
	if rows[0].Name != "alpha" || !rows[0].Dir || rows[0].Expanded {
		t.Fatalf("目录应排在最前且默认收起：%+v", rows[0])
	}
	if rows[1].Name != "beta" || rows[2].Name != "A.txt" || rows[3].Name != "b.txt" || rows[2].Dir || rows[3].Dir {
		t.Fatalf("排序不符（目录在前、名称忽略大小写）：%+v", rows)
	}

	ToggleDir(&s, filepath.Join(root, "alpha"), host)
	rows = FileRows(&s, root)
	if len(rows) != 5 || rows[1].Name != "inner.txt" || rows[1].Depth != 1 {
		t.Fatalf("展开目录应插入子项：%+v", rows)
	}
	if !rows[0].Expanded {
		t.Fatalf("目录应标记为展开：%+v", rows[0])
	}

	writeTestFile(t, filepath.Join(root, "c.txt"), "c")
	RefreshTree(&s, host)
	rows = FileRows(&s, root)
	found := false
	for _, row := range rows {
		if row.Name == "c.txt" {
			found = true
		}
	}
	if !found {
		t.Fatalf("刷新后应看到新文件：%+v", rows)
	}
	if len(rows) != 6 || rows[1].Name != "inner.txt" {
		t.Fatalf("刷新应保留展开状态：%+v", rows)
	}
}

func TestOpenPreviewAndRejects(t *testing.T) {
	root := t.TempDir()
	src := filepath.Join(root, "main.go")
	writeTestFile(t, src, "package main\n\nfunc main() {}\n")
	binary := filepath.Join(root, "a.bin")
	if err := os.WriteFile(binary, []byte{1, 2, 0, 4}, 0o644); err != nil {
		t.Fatal(err)
	}
	large := filepath.Join(root, "big.txt")
	if err := os.WriteFile(large, bytes.Repeat([]byte("a"), 600*1024), 0o644); err != nil {
		t.Fatal(err)
	}

	host := &fakeHost{windowWidth: 1180}
	s := NewState()
	ShowFiles(&s, host)

	OpenFile(&s, src, host)
	if !s.open || s.view != ViewPreview || s.editor == nil {
		t.Fatalf("应切到文件预览：%+v", s)
	}
	view := ViewOf(&s, root, 280, 283, false, host)
	if !view.File || view.FileName != "main.go" || view.FilePath != src || view.Editor == nil {
		t.Fatalf("预览视图不符：%+v", view)
	}
	ShowFiles(&s, host)
	if s.view != ViewFiles || s.editor != nil || s.file != "" {
		t.Fatalf("返回列表应清空预览：%+v", s)
	}

	OpenFile(&s, binary, host)
	if s.view != ViewFiles || !strings.Contains(s.err, "二进制") {
		t.Fatalf("二进制文件应被拒绝：view=%q err=%q", s.view, s.err)
	}
	OpenFile(&s, large, host)
	if s.view != ViewFiles || !strings.Contains(s.err, "过大") {
		t.Fatalf("过大文件应被拒绝：view=%q err=%q", s.view, s.err)
	}
}

func TestSearchRows(t *testing.T) {
	root := t.TempDir()
	writeTestFile(t, filepath.Join(root, "Alpha.go"), "package a")
	if err := os.MkdirAll(filepath.Join(root, "sub"), 0o755); err != nil {
		t.Fatal(err)
	}
	writeTestFile(t, filepath.Join(root, "sub", "beta.go"), "package b")
	writeTestFile(t, filepath.Join(root, "notes.txt"), "x")
	if err := os.MkdirAll(filepath.Join(root, ".git"), 0o755); err != nil {
		t.Fatal(err)
	}
	writeTestFile(t, filepath.Join(root, ".git", "hook.go"), "x")

	host := &fakeHost{windowWidth: 1180}
	s := NewState()
	ShowFiles(&s, host)

	s.search = "api"
	if view := ViewOf(&s, root, 280, 283, false, host); !view.SearchActive || len(view.Rows) != 0 {
		t.Fatalf("无匹配时结果应为空：%+v", view.Rows)
	}
	s.search = "alpha"
	view := ViewOf(&s, root, 280, 283, false, host)
	if !view.SearchActive || len(view.Rows) != 1 || view.Rows[0].Name != "Alpha.go" {
		t.Fatalf("名称过滤不符：%+v", view.Rows)
	}
	s.search = "sub/beta"
	view = ViewOf(&s, root, 280, 283, false, host)
	if len(view.Rows) != 1 || view.Rows[0].Detail != "sub" {
		t.Fatalf("路径过滤不符：%+v", view.Rows)
	}
	if view.Selected == nil || *view.Selected != 0 {
		t.Fatalf("新查询应选中第一项：%+v", view.Selected)
	}
	s.searchSelected = 5
	view = ViewOf(&s, root, 280, 283, false, host)
	if *view.Selected != 0 {
		t.Fatalf("选中下标应夹在结果范围内：%d", *view.Selected)
	}
	s.search = "hook"
	if view = ViewOf(&s, root, 280, 283, false, host); len(view.Rows) != 0 {
		t.Fatalf(".git 应被跳过：%+v", view.Rows)
	}

	writeTestFile(t, filepath.Join(root, "delta.go"), "x")
	s.search = "delta"
	if view = ViewOf(&s, root, 280, 283, false, host); len(view.Rows) != 1 {
		t.Fatalf("应找到 delta.go：%+v", view.Rows)
	}
	writeTestFile(t, filepath.Join(root, "delta2.go"), "x")
	if view = ViewOf(&s, root, 280, 283, false, host); len(view.Rows) != 1 {
		t.Fatalf("同一查询应命中缓存：%+v", view.Rows)
	}
	RefreshTree(&s, host)
	if view = ViewOf(&s, root, 280, 283, false, host); len(view.Rows) != 2 {
		t.Fatalf("刷新后应看到新文件：%+v", view.Rows)
	}

	s.search = ""
	if view = ViewOf(&s, root, 280, 283, false, host); view.SearchActive || len(view.Rows) == 0 {
		t.Fatalf("空查询应显示文件树：%+v", view)
	}
}

func TestWidthFor(t *testing.T) {
	if got := WidthFor(640, 0, 283, false); got != 640 {
		t.Fatalf("无窗口时应原样返回：%v", got)
	}
	if got := WidthFor(640, 1180, 283, false); got != 551 {
		t.Fatalf("应给会话列保留 300px：%v", got)
	}
	if got := WidthFor(300, 1180, 283, false); got != 300 {
		t.Fatalf("小于可用空间时不应改动：%v", got)
	}
	if got := WidthFor(640, 900, 420, false); got != MinWidth {
		t.Fatalf("空间不足时应夹到下限：%v", got)
	}
	if got := WidthFor(640, 1180, 283, true); got != 640 {
		t.Fatalf("侧栏收起时应允许更宽：%v", got)
	}
}

func TestExpandHome(t *testing.T) {
	home, err := os.UserHomeDir()
	if err != nil {
		t.Skip("没有用户主目录")
	}
	if got := expandHome("~"); got != home {
		t.Fatalf("~ = %q，期望 %q", got, home)
	}
	if got := expandHome("~/docs"); got != filepath.Join(home, "docs") {
		t.Fatalf("~/docs = %q", got)
	}
	if got := expandHome("/tmp/x"); got != "/tmp/x" {
		t.Fatalf("绝对路径不应改写：%q", got)
	}
}
