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
	ID            string
	Title         string
	Workspace     string
	Archived      bool
	Manageable    bool
	ModelIndex    int
	ThinkingLevel string
	Draft         *string
	Cursor        int
	// PendingCursor 是应用层刚写入文本后要落到的光标；nil 表示没有待应用位置。
	PendingCursor *int
	Busy          bool
	Stopping      bool
	Compacting    bool
	Status        string
	Approval      string
	Rows          []TranscriptRow
	Commands      []session.Command
	Slash         *SlashView
	Mention       *MentionView
	Images        []PendingImage
	Queued        []QueuedMessage
	Queue         *myui.ListState
	Expanded      map[string]bool
	List          *myui.ListState
	Turns         []Turn
	Rail          *RailState
	Usage         session.ContextUsage
	Panel         *PanelView
	Goal          string
	Compact       bool
	Latest        bool
	// Subagents 是当前会话的全部子agent；标题栏据此显示徽标与菜单。
	Subagents []SubagentView
	// Subagent 是当前打开详情页的子agent；没有打开时为 nil。
	Subagent *SubagentView
}

// SubagentView 是一个子agent 的只读视图。Blocks 是子会话自己的转录块，
// Rows 由详情页用与主会话相同的投影生成；List 与 Expanded 是该子agent 独有的
// 滚动位置与展开状态。
type SubagentView struct {
	ID          string
	Description string
	Status      domain.SubagentStatus
	Error       string
	// ModelLabel 是子会话使用的模型显示名；为空表示没有模型信息，详情页沿用父会话标签。
	ModelLabel string
	// Loading 报告历史子agent 的消息正在加载。
	Loading  bool
	Blocks   []domain.Block
	List     *myui.ListState
	Expanded map[string]bool
}

// MentionView 是输入框上方的 @ 文件候选；List 保存滚动位置并由动作滚动。
type MentionView struct {
	Rows     []MentionRow
	Selected int
	List     *myui.ListState
	// More 报告匹配数超过展示上限，提示用户继续输入缩小范围。
	More bool
}

// SlashView 是输入框上方的斜杠命令候选；Selected 与 List 由控件原地更新。
type SlashView struct {
	Selected *int
	List     *myui.ListState
}

// PendingImage 是输入框里待发送的图片；Source 用于缩略图。
type PendingImage struct {
	Name   string
	Source myui.ImageSource
}

// QueuedMessage 是生成中排队的输入；Text 为空时表示纯图片消息。
type QueuedMessage struct {
	Text       string
	ImageCount int
}

// MentionRow 是 @ 候选弹层的一行；Name 是末段名称，Detail 是父目录。
type MentionRow struct {
	Name   string
	Path   string
	Detail string
	Dir    bool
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
	SteerQueued      func()
	EditQueued       func(index int)
	RemoveQueued     func(index int)
	SendQueued       func(index int)
	Stop             func()
	SetModel         func(index int)
	SetThinking      func(level string)
	InsertCommand    func(name string)
	EnsureCommands   func()
	SetCursor        func(pos int)
	History          func(text string, delta int, atStart bool) (string, bool)
	MoveSlash        func(text string, delta int)
	PickSlash        func(text string) string
	DismissSlash     func(text string)
	PickMention      func(text string, index int) string
	MoveMention      func(text string, delta int)
	DismissMention   func(text string)
	SetApproval      func(mode string)
	AttachFiles      func()
	AttachImages     func()
	PasteImage       func() bool
	RemoveImage      func(index int)
	Copy             func(text string)
	CopyReply        func(id string)
	ForkReply        func(id string)
	SetTheme         func(source mygo.ThemeSource)
	ToggleSidebar    func()
	ResizeSidebar    func(delta float32)
	EndSidebarResize func()
	OpenSettings     func()
	OpenPlugins      func()
	OpenSubagent     func(id string)
	CloseSubagent    func()
	InstallUpdate    func()

	JumpBlock    func(id string)
	PreviousTurn func()
	NextTurn     func()
	JumpTop      func()
	JumpLatest   func()

	RunGoalCommand func(text string)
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
	UpdateVersion     string
	Updating          bool
	UpdateProgress    float64
	Rename            *RenameState
	Current           SessionView
	Actions           Actions
}
