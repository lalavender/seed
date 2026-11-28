// Package components 只负责渲染；状态与动作由上层 ui.app 通过 Model 注入。
package components

import (
	"github.com/egoist/mygo"
	"github.com/egoist/mygo/plugins/terminal"
	myui "github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/editor"
	"github.com/egoist/mygo/ui/markdown"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
)

// SessionItem 是侧栏一行的只读数据。
type SessionItem struct {
	ID       string
	Title    string
	Busy     bool
	Pinned   bool
	Archived bool
}

// Project 是侧栏里的一个项目及其会话。
type Project struct {
	Workspace     string
	Name          string
	Collapsed     bool
	Pinned        bool
	ShowArchived  bool
	ArchivedCount int
	Sessions      []SessionItem
}

// SessionView 是当前会话的只读视图状态；Draft/Expanded/List/Rail 由控件原地修改。
type SessionView struct {
	Title         string
	Workspace     string
	ModelIndex    int
	ThinkingLevel string
	Draft         *string
	Busy          bool
	Stopping      bool
	Status        string
	Approval      string
	Blocks        []domain.Block
	Commands      []session.Command
	Expanded      map[string]bool
	List          *myui.ListState
	Turns         []Turn
	Rail          *RailState
	Usage         session.ContextUsage
	Panel         *PanelView
	Compact       bool
	Latest        bool
}

// PanelView 是右侧面板的只读视图；关闭时 Model 里为 nil。
type PanelView struct {
	Home         bool
	File         bool
	Width        float32
	Rows         []PanelRow
	Err          string
	List         *myui.ListState
	FileName     string
	FilePath     string
	Editor       *editor.State
	Terminal     *terminal.Terminal
	Search       *string
	SearchActive bool
	SearchFull   bool
	SearchLimit  int
	Selected     *int
}

// PanelRow 是文件树或搜索结果的一行；Depth 决定缩进，Detail 是相对路径提示。
type PanelRow struct {
	Name     string
	Path     string
	Depth    int
	Dir      bool
	Expanded bool
	Detail   string
}

// Turn 是左缘刻度栏上的一条用户消息；Row 是它在转录中的行号。
type Turn struct {
	ID  string
	Row int
}

// RailState 保存刻度栏上一帧的绘制高度与悬停的刻度；由控件原地修改。
type RailState struct {
	Height float32
	Hover  int
}

// RenameState 是重命名浮层的标题与草稿。
type RenameState struct {
	Title string
	Draft *string
}

// Actions 是组件回调到 app 的动作集合。
type Actions struct {
	NewSession       func()
	SelectSession    func(id string)
	OpenProject      func(index int)
	Send             func(text string)
	Stop             func()
	SetModel         func(index int)
	SetThinking      func(level string)
	InsertCommand    func(name string)
	EnsureCommands   func()
	SetApproval      func(mode string)
	AttachFiles      func()
	Copy             func(text string)
	CopyReply        func(id string)
	SetTheme         func(source mygo.ThemeSource)
	ToggleSidebar    func()
	ResizeSidebar    func(delta float32)
	EndSidebarResize func()
	OpenSettings     func()
	OpenPlugins      func()

	JumpBlock    func(id string)
	PreviousTurn func()
	NextTurn     func()
	JumpTop      func()
	JumpLatest   func()

	TogglePanel    func()
	ShowPanelHome  func()
	ShowPanelFiles func()
	TogglePanelDir func(path string)
	OpenPanelFile  func(path string)
	RefreshPanel   func()
	OpenTerminal   func()
	ResizePanel    func(delta float32)
	EndPanelResize func()

	ToggleProject       func(index int)
	NewSessionInProject func(index int)
	ToggleProjectPin    func(index int)
	BeginProjectRename  func(index int)
	ToggleShowArchived  func(index int)

	NewWorkspace    func()
	ImportWorkspace func()
	RemoveWorkspace func(index int)

	ToggleSessionPin     func(id string)
	BeginSessionRename   func(id string)
	ToggleSessionArchive func(id string)
	DeleteSession        func(id string)
	ExportSession        func(id string)
	ConfirmRename        func()
	CancelRename         func()
}

// Model 是一次渲染需要的全部数据与动作。
type Model struct {
	Palette           Palette
	Markdown          *markdown.Options
	Theme             mygo.ThemeSource
	ModelLabels       []string
	Projects          []Project
	ActiveProject     int
	SelectedSessionID string
	SidebarCollapsed  bool
	SidebarWidth      float32
	Rename            *RenameState
	Current           SessionView
	Actions           Actions
}
