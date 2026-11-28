package panel

import (
	"bytes"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"github.com/egoist/mygo/plugins/terminal"
	myui "github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/editor"

	"seed-desktop/internal/fonts"
	"seed-desktop/internal/ui/components"
)

const (
	// ViewHome 是面板的功能入口视图。
	ViewHome = "home"
	// ViewFiles 是工作区文件浏览视图。
	ViewFiles = "files"
	// ViewPreview 是单个文件的只读预览视图。
	ViewPreview = "file"
	// ViewTerminal 是工作区内嵌终端视图。
	ViewTerminal = "terminal"
)

const (
	// DefaultWidth 是面板默认宽度。
	DefaultWidth float32 = 280
	// MinWidth 是拖动下限。
	MinWidth float32 = 200
	// MaxWidth 是拖动上限；窗口空间不足时按 WidthFor 收敛。
	MaxWidth float32 = 640
	// fileMaxBytes 是文件预览的大小上限。
	fileMaxBytes = 512 * 1024
	// searchMaxRows 是搜索结果显示上限。
	searchMaxRows = 80
	// searchMaxVisited 是搜索时最多遍历的目录项数。
	searchMaxVisited = 20000
	// minChatWidth 是会话列在面板打开时保留的最小宽度。
	minChatWidth float32 = 300
	// minChatGap 是会话列两侧固定占位：外框 10 + 分隔条 10 + 刻度栏 26。
	minChatGap float32 = 46
	// compactChatWidth 低于该会话宽度时输入区进入紧凑模式。
	compactChatWidth float32 = 520
)

// skipDirs 是搜索时跳过的依赖与缓存目录。
var skipDirs = map[string]bool{
	".git": true, ".venv": true, "node_modules": true, "__pycache__": true,
	".uv-cache": true, ".pytest_cache": true, ".ruff_cache": true, ".hypothesis": true,
}

// Host 是面板操作对应用外壳的依赖。
type Host interface {
	// Refresh 请求重绘窗口。
	Refresh()
	// SaveConfig 持久化桌面端设置（拖动结束后调用）。
	SaveConfig()
	// WindowSize 返回窗口宽高；没有窗口（如测试）时返回 0, 0。
	WindowSize() (width, height int)
}

// State 是右侧面板的开关、当前视图、文件树缓存与打开的文件。
type State struct {
	open     bool
	view     string
	expanded map[string]bool
	entries  map[string][]fileEntry
	err      string
	list     myui.ListState
	file     string
	editor   *editor.State
	search   string
	results  []components.PanelRow
	// resultsFor 是搜索结果对应的查询，查询变化时重算。
	resultsFor     string
	resultsFull    bool
	searchList     myui.ListState
	searchSelected int
	term           *terminal.Terminal
}

// fileEntry 是一次目录列举中的条目。
type fileEntry struct {
	Name  string
	Path  string
	IsDir bool
}

// NewState 返回初始面板状态：关闭，停在功能入口。
func NewState() State {
	return State{
		view:     ViewHome,
		expanded: map[string]bool{},
		entries:  map[string][]fileEntry{},
	}
}

// Open 报告面板是否打开。
func (s *State) Open() bool { return s.open }

// Close 收起面板（不结束终端进程）。
func (s *State) Close() { s.open = false }

// CloseTerminal 结束内嵌终端进程。
func (s *State) CloseTerminal() {
	if s.term != nil {
		_ = s.term.Close()
		s.term = nil
	}
}

// Toggle 切换面板；打开时回到功能入口。
func Toggle(s *State, host Host) {
	if s.open {
		s.open = false
	} else {
		s.open = true
		s.view = ViewHome
	}
	host.Refresh()
}

// ShowHome 切回面板的功能入口。
func ShowHome(s *State, host Host) {
	s.open = true
	s.view = ViewHome
	host.Refresh()
}

// ShowFiles 打开面板的文件视图并清掉上次的错误；离开预览时释放编辑器。
func ShowFiles(s *State, host Host) {
	s.open = true
	s.view = ViewFiles
	s.err = ""
	s.file = ""
	s.editor = nil
	host.Refresh()
}

// ToggleDir 展开或折叠文件树的一层目录。
func ToggleDir(s *State, path string, host Host) {
	if path == "" {
		return
	}
	if s.expanded[path] {
		delete(s.expanded, path)
	} else {
		s.expanded[path] = true
	}
	host.Refresh()
}

// OpenFile 在面板内以只读高亮模式打开文件；二进制或过大时提示。
func OpenFile(s *State, path string, host Host) {
	if path == "" {
		return
	}
	info, err := os.Stat(path)
	if err != nil {
		s.err = fmt.Sprintf("读取文件：%v", err)
		host.Refresh()
		return
	}
	if info.Size() > fileMaxBytes {
		s.err = fmt.Sprintf("文件过大（%d KB），无法预览", info.Size()/1024)
		host.Refresh()
		return
	}
	data, err := os.ReadFile(path)
	if err != nil {
		s.err = fmt.Sprintf("读取文件：%v", err)
		host.Refresh()
		return
	}
	head := data
	if len(head) > 8000 {
		head = head[:8000]
	}
	if bytes.IndexByte(head, 0) >= 0 {
		s.err = "二进制文件，无法预览"
		host.Refresh()
		return
	}
	name := filepath.Base(path)
	buf := editor.NewBuffer(string(data))
	buf.SetLanguage(editor.LanguageForText(name, string(data)))
	s.editor = &editor.State{
		Buffer:   buf,
		ReadOnly: true,
		SoftWrap: true,
		Font:     myui.Font{Family: fonts.Mono, Size: 12},
	}
	s.file = path
	s.err = ""
	s.open = true
	s.view = ViewPreview
	host.Refresh()
}

// RefreshTree 清空目录与搜索结果缓存并重读文件树。
func RefreshTree(s *State, host Host) {
	s.entries = map[string][]fileEntry{}
	s.results = nil
	s.resultsFor = ""
	s.resultsFull = false
	s.err = ""
	host.Refresh()
}

// OpenTerminal 在面板内打开终端并进入会话工作区；已打开时直接切回。
func OpenTerminal(s *State, workspace string, host Host) {
	s.open = true
	if s.term == nil {
		term, err := terminal.New(terminal.Options{
			Dir:              expandHome(workspace),
			ShellIntegration: true,
			Font:             terminal.Font{Family: fonts.Mono, Size: 12},
			Padding:          terminal.Padding{X: 6, Y: 6},
		})
		if err != nil {
			s.err = fmt.Sprintf("打开终端：%v", err)
			s.view = ViewHome
			host.Refresh()
			return
		}
		s.term = term
	}
	s.err = ""
	s.view = ViewTerminal
	host.Refresh()
}

// Resize 按拖动增量调整面板宽度并夹在范围内；宽度由调用方持有。
func Resize(width *float32, s *State, delta float32, host Host) {
	if !s.open || delta == 0 {
		return
	}
	next := *width + delta
	if next < MinWidth {
		next = MinWidth
	}
	if next > MaxWidth {
		next = MaxWidth
	}
	*width = next
	host.Refresh()
}

// WidthFor 把期望宽度限制在窗口内，给会话列留出最小宽度；
// windowWidth 为零（无窗口，如测试）时原样返回。
func WidthFor(width, windowWidth, sidebarWidth float32, collapsed bool) float32 {
	if windowWidth <= 0 {
		return width
	}
	sidebar := sidebarWidth
	if collapsed {
		sidebar = 52
	}
	room := windowWidth - sidebar - minChatGap - minChatWidth
	if room < MinWidth {
		room = MinWidth
	}
	return min(width, room)
}

// CompactChat 报告面板打开后会话列是否过窄，需要收起输入区次要控件。
func CompactChat(view *components.PanelView, sidebarWidth float32, collapsed bool, host Host) bool {
	if view == nil {
		return false
	}
	width, _ := host.WindowSize()
	if width <= 0 {
		return false
	}
	sidebar := sidebarWidth
	if collapsed {
		sidebar = 52
	}
	chatWidth := float32(width) - sidebar - minChatGap - view.Width
	return chatWidth < compactChatWidth
}

// ViewOf 投影右侧面板；关闭时返回 nil。
func ViewOf(s *State, workspace string, width, sidebarWidth float32, collapsed bool, host Host) *components.PanelView {
	if !s.open {
		return nil
	}
	windowWidth := float32(0)
	if w, _ := host.WindowSize(); w > 0 {
		windowWidth = float32(w)
	}
	view := &components.PanelView{
		Home:  s.view == ViewHome,
		Width: WidthFor(width, windowWidth, sidebarWidth, collapsed),
		Err:   s.err,
		List:  &s.list,
	}
	switch s.view {
	case ViewFiles:
		view.Search = &s.search
		if query := strings.TrimSpace(s.search); query != "" {
			view.SearchActive = true
			view.SearchLimit = searchMaxRows
			view.Rows, view.SearchFull = SearchRows(s, workspace, query)
			if len(view.Rows) > 0 {
				s.searchSelected = min(max(s.searchSelected, 0), len(view.Rows)-1)
			} else {
				s.searchSelected = 0
			}
			view.Selected = &s.searchSelected
			view.List = &s.searchList
		} else {
			view.Rows = FileRows(s, workspace)
		}
	case ViewPreview:
		view.File = true
		view.FilePath = s.file
		view.FileName = filepath.Base(s.file)
		view.Editor = s.editor
	case ViewTerminal:
		view.Terminal = s.term
	}
	return view
}

// SearchRows 在工作区递归按名称或相对路径过滤文件；结果按查询缓存。
func SearchRows(s *State, workspace, query string) ([]components.PanelRow, bool) {
	q := strings.ToLower(query)
	if s.resultsFor == q {
		return s.results, s.resultsFull
	}
	root := expandHome(workspace)
	sep := string(filepath.Separator)
	rows := make([]components.PanelRow, 0, 32)
	full := false
	visited := 0
	_ = filepath.WalkDir(root, func(path string, entry os.DirEntry, walkErr error) error {
		if walkErr != nil {
			return nil
		}
		if path != root {
			visited++
			if visited > searchMaxVisited || len(rows) >= searchMaxRows {
				full = true
				return filepath.SkipAll
			}
		}
		if entry.IsDir() {
			if path != root && skipDirs[entry.Name()] {
				return filepath.SkipDir
			}
			return nil
		}
		rel := strings.TrimPrefix(strings.TrimPrefix(path, root), sep)
		name := strings.ToLower(entry.Name())
		if !strings.Contains(name, q) && !strings.Contains(strings.ToLower(rel), q) {
			return nil
		}
		detail := filepath.Dir(rel)
		if detail == "." {
			detail = ""
		}
		rows = append(rows, components.PanelRow{Name: entry.Name(), Path: path, Detail: detail})
		return nil
	})
	s.results, s.resultsFor, s.resultsFull = rows, q, full
	s.searchSelected = 0
	return rows, full
}

// FileRows 把文件树展开为可见行；目录内容按需读取并缓存。
func FileRows(s *State, workspace string) []components.PanelRow {
	rows := make([]components.PanelRow, 0, 32)
	appendRows(s, expandHome(workspace), 0, &rows)
	return rows
}

// appendRows 先列出目录，再按展开状态递归追加子项。
func appendRows(s *State, dir string, depth int, rows *[]components.PanelRow) {
	entries, err := listDir(s, dir)
	if err != nil {
		if depth == 0 {
			s.err = fmt.Sprintf("读取工作区：%v", err)
		}
		return
	}
	for _, entry := range entries {
		expanded := entry.IsDir && s.expanded[entry.Path]
		*rows = append(*rows, components.PanelRow{
			Name:     entry.Name,
			Path:     entry.Path,
			Depth:    depth,
			Dir:      entry.IsDir,
			Expanded: expanded,
		})
		if expanded {
			appendRows(s, entry.Path, depth+1, rows)
		}
	}
}

// listDir 列举目录并缓存；目录在前，其余按名称忽略大小写排序。
func listDir(s *State, dir string) ([]fileEntry, error) {
	if entries, ok := s.entries[dir]; ok {
		return entries, nil
	}
	items, err := os.ReadDir(dir)
	if err != nil {
		return nil, err
	}
	entries := make([]fileEntry, 0, len(items))
	for _, item := range items {
		entries = append(entries, fileEntry{
			Name:  item.Name(),
			Path:  filepath.Join(dir, item.Name()),
			IsDir: item.IsDir(),
		})
	}
	sort.Slice(entries, func(i, j int) bool {
		if entries[i].IsDir != entries[j].IsDir {
			return entries[i].IsDir
		}
		return strings.ToLower(entries[i].Name) < strings.ToLower(entries[j].Name)
	})
	s.entries[dir] = entries
	return entries, nil
}

// expandHome 把 ~ 前缀展开为用户主目录；其他路径原样返回。
func expandHome(path string) string {
	path = strings.TrimSpace(path)
	if path == "~" || strings.HasPrefix(path, "~/") {
		if home, err := os.UserHomeDir(); err == nil {
			return filepath.Join(home, strings.TrimPrefix(path, "~"))
		}
	}
	return path
}
