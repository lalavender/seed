// Package ui 实现 seed 桌面端的单窗口界面：侧栏会话、头部、转录与输入框。
// 界面只消费 session.Client 的规范化事件，不解析线路 JSON。
package ui

import (
	"context"
	"fmt"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/egoist/mygo"
	myui "github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/markdown"

	"seed-desktop/internal/config"
	"seed-desktop/internal/domain"
	"seed-desktop/internal/fonts"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components"
	panelui "seed-desktop/internal/ui/components/panel"
	sessionui "seed-desktop/internal/ui/components/session"
	"seed-desktop/internal/ui/components/sidebar"
	"seed-desktop/internal/ui/plugins"
	"seed-desktop/internal/ui/settings"
)

// ClientFactory 为侧栏会话创建独立客户端；sessionPath 为空表示新建会话，
// launch 携带新会话的模型与思考强度启动参数。
type ClientFactory func(workspace, sessionPath string, launch session.Launch) (session.Client, error)

// Options 配置桌面端启动：客户端工厂、会话目录与默认工作区。
type Options struct {
	Factory ClientFactory
	Catalog session.Catalog
	// Workspace 是启动时显式指定的工作区；为空时使用保存的配置或默认工作区。
	Workspace string
	// DefaultWorkspace 覆盖没有任何工作区时使用的目录；为空时使用 ~/.seed/workspace。
	DefaultWorkspace string
}

// abortTimeout 是中止请求的等待上限，超时后强制断开会话进程。
const abortTimeout = 5 * time.Second

// maxIdleClients 是保留的已附着 RPC 客户端上限；超出时回收最久未使用的空闲会话。
const maxIdleClients = 3

// idleClientTTL 是空闲 RPC 客户端的回收时间；界面历史已由本地文件渲染，回收后可直接重连。
const idleClientTTL = 30 * time.Minute

// renameRequest 记录重命名前后的标题，失败时回退。
type renameRequest struct {
	name           string
	prevTitle      string
	prevStateTitle string
}

// chat 是一个侧栏会话的界面状态。
type chat struct {
	id                string
	title             string
	workspace         string
	sessionPath       string
	models            []session.Model
	model             int
	launch            session.Launch
	modelDone         chan struct{}
	promptDone        chan struct{}
	pendingModel      *session.Model
	pendingThinking   string
	stopping          bool
	commands          []session.Command
	commandsLoaded    bool
	goalCommandsTried bool
	seed              bool
	client            session.Client
	lastUsed          uint64
	lastActive        time.Time
	historyLoaded     bool
	state             domain.SessionState
	usage             session.ContextUsage
	panel             panelui.State
	attached          bool
	connecting        bool
	pendingPrompt     string
	pendingRename     *renameRequest
	waiting           bool
	stopRequested     bool
	queued            []queuedMessage
	queueList         myui.ListState
	queueWG           sync.WaitGroup
	steerDone         chan struct{}
	pendingCommands   []string
	pendingCompact    *string
	pendingFork       string
	discarded         atomic.Bool
	forking           bool
	images            []chatImage
	pendingImages     []chatImage
	list              myui.ListState
	subagentOpenID    string
	subagentUI        map[string]*subagentUI
	rail              components.RailState
	draft             string
	cursor            int
	// pendingCursor 是应用层刚写入文本后要落到的光标（rune 偏移）；
	// 输入框重建时据此纠正光标，避免停在补全前的旧位置。
	pendingCursor *int
	expanded      map[string]bool
	jump          sessionui.JumpState
	mention       mentionState
	slash         slashState
	history       []string
	historyIndex  int
	historyDraft  string
}

// subagentUI 是子agent 详情页的界面状态：滚动位置、展开状态与历史加载进度。
// 每个子agent 独立一份，切换子agent 时不串滚动位置与展开状态。
type subagentUI struct {
	list     myui.ListState
	expanded map[string]bool
	loading  bool
}

// app 持有窗口、会话列表与客户端工厂。
type app struct {
	win                      *mygo.Window
	md                       markdown.Options
	factory                  ClientFactory
	version                  string
	catalog                  session.Catalog
	preview                  session.Client
	previewWorkspace         string
	previewLoading           bool
	previewError             error
	previewWaiters           []previewWaiter
	previewGen               uint64
	chats                    []*chat
	clientClock              uint64
	pending                  *chat
	side                     sidebar.State
	selected                 string
	activeProject            string
	mdDark                   bool
	mdFont                   string
	theme                    mygo.ThemeSource
	panelWidth               float32
	settings                 settings.State
	settingsFontList         myui.ListState
	modelCatalog             session.ModelCatalog
	modelCatalogLoaded       bool
	modelCatalogLoading      bool
	modelCatalogError        string
	modelCatalogGen          uint64
	modelCatalogQuery        string
	modelCatalogProvider     string
	modelCatalogList         myui.ListState
	modelForm                settings.CustomForm
	modelFormOpen            bool
	modelFormBusy            bool
	modelFormTesting         bool
	modelFormError           string
	modelFormResult          *session.ModelTestResult
	modelTesting             map[string]bool
	modelTestResults         map[string]session.ModelTestResult
	confirmMessage           func(mygo.MessageOptions) (mygo.MessageResult, error)
	plugins                  plugins.State
	fontOptions              []string
	systemFontOptions        []string
	fontsLoaded              bool
	knownModels              []session.Model
	thinkingByModel          map[string]string
	approval                 string
	config                   config.Store
	defaultWorkspaceOverride string
	closed                   atomic.Bool
	idleTimer                *time.Timer
	idleGen                  uint64
	updateRelease            *mygo.Update
	updateVersion            string
	updating                 atomic.Bool
	updateProgress           float64
	updateError              string
}

// Run 创建单窗口并进入应用事件循环。
func Run(opts Options) error {
	if err := fonts.Register(); err != nil {
		return err
	}
	a := newApp(opts, config.Default())
	mygo.App.WhenReady(func() {
		mygo.Theme.SetSource(a.theme)
		a.win = mygo.NewWindow(mygo.WindowOptions{
			Title:           "seed",
			Width:           1180,
			Height:          780,
			MinWidth:        900,
			MinHeight:       600,
			BackgroundColor: "light-dark(#FEFAE0, #131316)",
			Content:         myui.View(a.view),
		})
		// 图标已嵌入二进制；窗口或 Dock 图标设置失败不阻止启动。
		_ = a.win.SetIcon(iconPNG)
		_ = mygo.App.Dock.SetIcon(iconPNG)
		// 单窗口应用没有第二个入口：关窗后必须退出，否则只留下一个没有界面的
		// 进程，点 Dock 图标也回不来（mygo 的 reopen 只派发 OnActivate 事件）。
		// 用 Exit 而不是 Quit：Quit 要等事件循环收尾，无窗口时这一步可能走不完，
		// 实测第一次 SIGTERM（走 Quit）就没能把进程结束掉。
		a.win.OnClosed(func() {
			a.close()
			mygo.App.Exit(0)
		})
		// 关闭按钮和 ⌘W 走的是 windowWillClose:，mygo 在那里释放 surface 就返回，
		// 不会触发 OnClosed。窗口一旦被系统重新显示，就成了没有内容视图的空壳：
		// 标题栏归 AppKit 绘制仍然正常，内容区的鼠标和键盘却全部丢弃（surfaceOf
		// 拿不到 surface 就直接返回）。所以这里先拦下关闭，再自己退出。
		a.win.OnClose(func(e *mygo.CloseEvent) {
			e.PreventDefault()
			a.close()
			mygo.App.Exit(0)
		})
		go a.checkForUpdate()
		workspaces := append([]string(nil), a.side.Workspaces...)
		for i, workspace := range workspaces {
			go a.loadCatalog(workspace, i == 0)
		}
		a.loadDraftPreview(a.pending)
	})
	return mygo.App.Run()
}

// newApp 构造初始界面：一个空会话草稿，历史会话由 Catalog 异步填充。
func newApp(opts Options, store config.Store) *app {
	saved := store.Load().Desktop
	uiFont := saved.Font
	if uiFont == "" || uiFont == "LXGW WenKai Screen" {
		uiFont = fonts.UI
	}
	approval := saved.Approval
	if approval == "" {
		approval = "auto"
	}
	a := &app{
		factory:                  opts.Factory,
		version:                  appVersion(),
		catalog:                  opts.Catalog,
		theme:                    mygo.ThemeSystem,
		side:                     sidebar.New(),
		panelWidth:               panelui.DefaultWidth,
		settings:                 settings.State{Font: uiFont},
		thinkingByModel:          map[string]string{},
		modelTesting:             map[string]bool{},
		modelTestResults:         map[string]session.ModelTestResult{},
		approval:                 approval,
		config:                   store,
		defaultWorkspaceOverride: opts.DefaultWorkspace,
	}
	for key, level := range saved.ThinkingByModel {
		a.thinkingByModel[key] = level
	}
	launchWorkspace := ""
	if explicit := strings.TrimSpace(opts.Workspace); explicit != "" {
		launchWorkspace = sidebar.NormalizeWorkspace(explicit)
	}
	savedWorkspaces := 0
	for _, known := range saved.Workspaces {
		known = strings.TrimSpace(known)
		if known == "" {
			continue
		}
		a.rememberWorkspace(sidebar.NormalizeWorkspace(known))
		savedWorkspaces++
	}
	if savedWorkspaces == 0 {
		if launchWorkspace != "" {
			a.rememberWorkspace(launchWorkspace)
		} else {
			fallback := prepareDefaultWorkspace(opts.DefaultWorkspace)
			if fallback == "" {
				fallback = sidebar.NormalizeWorkspace(".")
			}
			a.rememberWorkspace(fallback)
		}
	}
	for _, workspace := range saved.PinnedProjects {
		a.side.PinnedProjects[workspace] = true
	}
	for _, id := range saved.PinnedSessions {
		a.side.PinnedSessions[id] = true
	}
	for _, id := range saved.ArchivedSessions {
		a.side.Archived[id] = true
	}
	for key, name := range saved.Aliases {
		a.side.Aliases[key] = name
	}
	for _, workspace := range saved.ShowArchived {
		a.side.ShowArchived[workspace] = true
	}
	for _, workspace := range saved.CollapsedProjects {
		a.side.CollapsedProjects[workspace] = true
	}
	a.side.Collapsed = saved.SidebarCollapsed
	if saved.SidebarWidth > 0 {
		width := saved.SidebarWidth
		if width < sidebar.MinWidth {
			width = sidebar.MinWidth
		}
		if width > sidebar.MaxWidth {
			width = sidebar.MaxWidth
		}
		a.side.Width = width
	}
	if saved.PanelWidth > 0 {
		width := saved.PanelWidth
		if width < panelui.MinWidth {
			width = panelui.MinWidth
		}
		if width > panelui.MaxWidth {
			width = panelui.MaxWidth
		}
		a.panelWidth = width
	}
	defaultWorkspace := sidebar.NormalizeWorkspace(".")
	if len(a.side.Workspaces) > 0 {
		defaultWorkspace = a.side.Workspaces[0]
		if launchWorkspace != "" && a.side.HasWorkspace(launchWorkspace) {
			defaultWorkspace = launchWorkspace
		}
	}
	a.pending = a.newDraftChat(defaultWorkspace)
	return a
}

// newChat 创建会话视图。
func newChat(id, title, workspace string, model int, seed bool) *chat {
	return &chat{
		id:           id,
		title:        title,
		workspace:    workspace,
		model:        model,
		seed:         seed,
		state:        domain.SessionState{Stream: domain.StreamIdle},
		panel:        panelui.NewState(),
		expanded:     make(map[string]bool),
		commands:     desktopCommands(),
		historyIndex: -1,
		cursor:       -1,
	}
}

// newDraft 创建未落库的新会话草稿。
func newDraft(workspace string) *chat {
	return newChat(fmt.Sprintf("draft-%d", time.Now().UnixNano()), "新会话", workspace, 0, false)
}

// newDraftChat 创建草稿并带上最近会话的模型列表供预选。
func (a *app) newDraftChat(workspace string) *chat {
	c := newDraft(workspace)
	if len(a.knownModels) > 0 {
		c.models = append([]session.Model(nil), a.knownModels...)
	}
	return c
}

// current 返回当前展示的会话：优先未落库的新会话草稿。
func (a *app) current() *chat {
	if a.pending != nil {
		return a.pending
	}
	for _, c := range a.chats {
		if c.id == a.selected {
			return c
		}
	}
	if len(a.chats) > 0 {
		return a.chats[0]
	}
	return nil
}

// setTheme 切换应用外观；原生控件与自定义视图一起换色。
func (a *app) setTheme(source mygo.ThemeSource) {
	a.theme = source
	mygo.Theme.SetSource(source)
	if a.win != nil {
		a.win.Invalidate()
	}
}

// openSettings 打开设置页并异步加载模型目录。
func (a *app) openSettings() {
	a.plugins.Close()
	if c := a.current(); c != nil {
		c.panel.Close()
	}
	a.settingsFontList = myui.ListState{}
	a.settings.OpenPage()
	a.modelCatalogQuery = ""
	a.modelCatalogProvider = ""
	a.modelCatalogList = myui.ListState{}
	if a.settingsClient() != nil {
		a.loadModelCatalog()
		return
	}
	a.modelCatalogLoading = true
	a.modelCatalogError = ""
	a.previewError = nil
	a.invalidateCommands()
	a.refresh()
	a.ensurePreview(a.currentWorkspace(), func(client session.Client, err error) {
		if err != nil {
			a.modelCatalogLoading = false
			a.modelCatalogError = "模型目录读取失败：" + err.Error()
			a.refresh()
			return
		}
		a.loadModelCatalog()
	})
}

// setApproval 切换审批模式并持久化。
func (a *app) setApproval(mode string) {
	if mode == "" || mode == a.approval {
		return
	}
	a.approval = mode
	a.saveConfig()
	a.refresh()
}

// closeSettings 关闭设置页，返回会话界面。
func (a *app) closeSettings() {
	a.settings.Close()
	a.modelFormOpen = false
	a.modelFormBusy = false
	a.modelFormTesting = false
	a.modelFormError = ""
	a.modelFormResult = nil
	a.refresh()
}

// selectSettingsCategory 切换设置分类。
func (a *app) selectSettingsCategory(index int) {
	a.settings.Select(index)
	a.refresh()
}

// setUIFont 切换界面字体，写入配置并在下一帧重建 Markdown 主题。
func (a *app) setUIFont(name string) {
	if name == "" || name == a.settings.Font {
		return
	}
	a.settings.SetFont(name)
	a.saveConfig()
	a.refresh()
}

// fontChoices 分别列出内置与系统字体，首次调用后缓存。
func (a *app) fontChoices() (builtin, system []string) {
	if a.fontsLoaded {
		return a.fontOptions, a.systemFontOptions
	}
	a.fontsLoaded = true
	for _, family := range myui.FontFamilies() {
		if family.Registered {
			a.fontOptions = append(a.fontOptions, family.Name)
		} else {
			a.systemFontOptions = append(a.systemFontOptions, family.Name)
		}
	}
	return a.fontOptions, a.systemFontOptions
}

// syncMarkdown 在明暗或界面字体变化时重建 Markdown 主题。
func (a *app) syncMarkdown(p components.Palette) {
	if a.md.Theme != nil && a.mdDark == p.IsDark() && a.mdFont == a.settings.Font {
		return
	}
	a.md.Theme = components.MarkdownTheme(p, a.settings.Font)
	a.mdDark = p.IsDark()
	a.mdFont = a.settings.Font
}

// newSession 在当前项目下打开未落库的新会话草稿。
func (a *app) newSession() {
	workspace := "~"
	if current := a.current(); current != nil {
		workspace = current.workspace
	}
	a.startPending(workspace)
}

// ensure 在发送消息或执行会话操作时创建并附着客户端；启动与切换会话只渲染本地历史。
func (a *app) ensure(c *chat) {
	if c == nil {
		return
	}
	a.touchClient(c)
	if c.attached || a.win == nil || c.discarded.Load() || a.updating.Load() {
		return
	}
	c.attached = true
	c.connecting = true
	launch := a.takeLaunch(c)
	go a.attach(c, launch)
}

// ensureCommands 首次输入斜杠时按需加载命令；没有聊天客户端时用工作区预览客户端。
func (a *app) ensureCommands(c *chat) {
	if c == nil || c.commandsLoaded {
		return
	}
	if c.client != nil {
		c.commandsLoaded = true
		go a.loadCommands(c, c.client)
		return
	}
	c.commandsLoaded = true
	a.ensurePreview(c.workspace, func(client session.Client, err error) {
		if err != nil || client == nil {
			c.commandsLoaded = true
			return
		}
		a.loadPreviewCommands(c, client)
	})
}

// takeLaunch 取出未落库会话的预选作为启动参数；失败重试时复用同一组参数。
func (a *app) takeLaunch(c *chat) session.Launch {
	if c.sessionPath != "" {
		return session.Launch{}
	}
	if c.launch.Model == "" && c.pendingModel != nil {
		c.launch = session.Launch{Provider: c.pendingModel.Provider, Model: c.pendingModel.ID}
		c.pendingModel = nil
	}
	return c.launch
}

// attach 创建子进程、恢复快照并启动事件泵；结果回到界面线程。
func (a *app) attach(c *chat, launch session.Launch) {
	client, err := a.factory(c.workspace, c.sessionPath, launch)
	if err != nil {
		a.update(func() {
			c.connecting = false
			failure := fmt.Errorf("创建客户端：%w", err)
			a.fail(c, failure)
		})
		return
	}
	if a.closed.Load() || c.discarded.Load() || a.updating.Load() {
		_ = client.Close()
		return
	}
	a.update(func() {
		if c.discarded.Load() {
			closeClient(client)
			return
		}
		c.client = client
	})
	snap, err := client.Attach(context.Background())
	if err != nil {
		_ = client.Close()
		a.update(func() {
			if c.discarded.Load() {
				return
			}
			c.client = nil
			c.connecting = false
			if c.pendingRename != nil {
				c.title = c.pendingRename.prevTitle
				c.state.Title = c.pendingRename.prevStateTitle
				c.pendingRename = nil
			}
			failure := fmt.Errorf("附着会话：%w", err)
			a.fail(c, failure)
		})
		return
	}
	if a.closed.Load() || c.discarded.Load() {
		_ = client.Close()
		return
	}
	a.update(func() {
		if c.discarded.Load() {
			return
		}
		c.connecting = false
		c.launch = session.Launch{}
		c.historyLoaded = true
		if snap.Meta.SessionPath != "" {
			c.sessionPath = snap.Meta.SessionPath
		}
		if c.seed {
			c.state = domain.Restore(snap.Messages)
			// 快照不包含子agent；旧的打开标记与详情页界面状态一起清掉，
			// 否则重新附着后可能落到一个同 ID 的新子agent 上自动弹页。
			c.subagentOpenID = ""
			c.subagentUI = nil
			if c.state.Title == "" {
				c.state.Title = snap.Meta.Title
			}
			if len(c.history) == 0 {
				c.history = historyFromBlocks(c.state.Blocks)
				c.historyIndex = -1
				c.historyDraft = ""
			}
		}
		if c.state.ThinkingLevel == "" {
			c.state.ThinkingLevel = snap.Meta.ThinkingLevel
		}
		c.models = snap.Models
		if len(snap.Models) > 0 {
			a.knownModels = append([]session.Model(nil), snap.Models...)
		}
		if len(c.models) == 0 && snap.Meta.Model != "" {
			name := snap.Meta.ModelName
			if name == "" {
				name = snap.Meta.Model
			}
			c.models = []session.Model{{Provider: snap.Meta.Provider, ID: snap.Meta.Model, Name: name}}
		}
		c.model = 0
		if idx := modelIndexOf(c.models, snap.Meta.Provider, snap.Meta.Model); idx >= 0 {
			c.model = idx
		}
		if a.pending != nil && a.pending != c && len(a.pending.models) == 0 && len(a.knownModels) > 0 {
			a.pending.models = append([]session.Model(nil), a.knownModels...)
		}
		if c.pendingThinking == "" {
			a.rememberThinking(
				session.Model{Provider: snap.Meta.Provider, ID: snap.Meta.Model},
				snap.Meta.ThinkingLevel,
			)
		}
		modelOp := c.pendingModel
		c.pendingModel = nil
		thinkingOp := c.pendingThinking
		c.pendingThinking = ""
		if modelOp != nil {
			if idx := modelIndexOf(c.models, modelOp.Provider, modelOp.ID); idx >= 0 {
				c.model = idx
			} else {
				c.models = append([]session.Model{*modelOp}, c.models...)
				c.model = 0
			}
		}
		if thinkingOp != "" {
			c.state.ThinkingLevel = thinkingOp
		}
		if c.pendingRename != nil {
			req := c.pendingRename
			c.pendingRename = nil
			a.sendRename(c, req)
		}
		prompt := c.pendingPrompt
		c.pendingPrompt = ""
		images := c.pendingImages
		c.pendingImages = nil
		if modelOp != nil || thinkingOp != "" || prompt != "" || len(images) > 0 {
			a.applyDraftSelection(c, client, modelOp, thinkingOp, prompt, images)
		}
		for _, command := range c.pendingCommands {
			a.dispatchCommand(c, command)
		}
		c.pendingCommands = nil
		if instructions := c.pendingCompact; instructions != nil {
			c.pendingCompact = nil
			a.compactWith(c, client, *instructions)
		}
		if c.pendingFork != "" {
			id := c.pendingFork
			c.pendingFork = ""
			a.forkReply(c, id)
		}
		a.touchClient(c)
		a.trimClients()
		c.commandsLoaded = false
		a.ensureCommands(c)
		if a.settings.Open {
			a.loadModelCatalog()
		}
	})
	if c.discarded.Load() {
		_ = client.Close()
		return
	}
	go a.loadStats(c, client)
	go a.loadChildSessions(c, client, snap.Meta.SessionPath)
	go a.refreshWorkspace(c.workspace)
	go a.pump(c, client.Events())
}

// applyDraftSelection 按序应用草稿预选的模型与思考强度，再发送排队消息。
func (a *app) applyDraftSelection(c *chat, client session.Client, model *session.Model, thinking, prompt string, images []chatImage) {
	c.waiting = prompt != "" || len(images) > 0
	go func() {
		if model != nil {
			if err := client.SetModel(context.Background(), model.Provider, model.ID); err != nil {
				a.update(func() { a.fail(c, fmt.Errorf("切换模型：%w", err)) })
			} else {
				go a.loadStats(c, client)
			}
		}
		if thinking != "" {
			if err := setThinkingRemote(client, thinking); err != nil {
				a.update(func() { a.fail(c, fmt.Errorf("设置思考强度：%w", err)) })
			} else {
				a.update(func() {
					if model, ok := a.currentModel(c); ok {
						a.rememberThinking(model, thinking)
					}
				})
			}
		}
		if prompt == "" && len(images) == 0 {
			return
		}
		if err := client.Prompt(context.Background(), session.Prompt{
			Text:   prompt,
			Images: toSessionImages(images),
		}); err != nil {
			a.update(func() {
				c.waiting = false
				a.fail(c, err)
			})
		}
	}()
}

// loadCommands 按需拉取会话可用斜杠命令并与内置命令合并。
func (a *app) loadCommands(c *chat, client session.Client) {
	commands, err := client.Commands(context.Background())
	a.update(func() {
		if err != nil || a.closed.Load() || c.client != client {
			c.commandsLoaded = false
			return
		}
		c.commands = mergeCommands(commands)
	})
}

// loadStats 异步拉取上下文用量；只应用到发起时的客户端仍在的会话。
func (a *app) loadStats(c *chat, client session.Client) {
	usage, err := client.Stats(context.Background())
	if err != nil {
		return
	}
	a.update(func() {
		if c.discarded.Load() || c.client != client {
			return
		}
		c.usage = usage
	})
}

// loadChildSessions 拉取会话目录的元数据，投影出 parentPath 的内部子会话并合并进状态。
// parentPath 取附着快照里的会话文件：界面线程的更新是异步投递的，不能用 c.sessionPath。
// 只作用于发起时的客户端。
func (a *app) loadChildSessions(c *chat, client session.Client, parentPath string) {
	entries, err := client.ListSessions(context.Background())
	if err != nil {
		return
	}
	infos := childInfos(entries, parentPath)
	if len(infos) == 0 {
		return
	}
	a.update(func() {
		if c.discarded.Load() || c.client != client {
			return
		}
		a.applySubagents(c, infos)
	})
}

// childInfos 从会话列表里投影出 parentPath 的内部子会话：父路径必须一致，
// 且 ParentSessionKind 非空（fork 与旧数据的 kind 为空，排除）。
func childInfos(entries []session.Entry, parentPath string) []domain.SubagentInfo {
	if parentPath == "" {
		return nil
	}
	infos := make([]domain.SubagentInfo, 0, len(entries))
	for _, entry := range entries {
		if entry.ParentSessionKind == "" || entry.ParentSessionPath != parentPath {
			continue
		}
		status := domain.SubagentStatus(entry.Status)
		if status != domain.SubagentFailed {
			status = domain.SubagentCompleted
		}
		infos = append(infos, domain.SubagentInfo{
			ID:            entry.ID,
			SessionPath:   entry.Path,
			Name:          entry.Title,
			Status:        status,
			ModelProvider: entry.ModelProvider,
			ModelID:       entry.ModelID,
		})
	}
	return infos
}

// applySubagents 合并历史子agent 元数据：只补缺失的 ID，live 状态优先。
func (a *app) applySubagents(c *chat, infos []domain.SubagentInfo) {
	c.state = domain.Reduce(c.state, domain.SubagentsDiscovered{Items: infos})
}

// applySubagentHistory 把历史子agent 的消息或加载失败落到状态里。
func (a *app) applySubagentHistory(c *chat, id string, messages []domain.Message, err error) {
	if err != nil {
		c.state = domain.Reduce(c.state, domain.SubagentHistoryFailed{ID: id, Error: err.Error()})
		return
	}
	c.state = domain.Reduce(c.state, domain.SubagentHistoryLoaded{ID: id, Messages: messages})
}

// openSubagent 按 ID 打开子agent 详情页；已结束且没有转录的历史子agent 才按需拉取消息。
// 运行中的子agent 由 live 事件填充，显示等待态而不请求历史。
func (a *app) openSubagent(c *chat, id string) {
	state, ok := c.subagentState(id)
	if !ok {
		return
	}
	c.subagentOpenID = id
	ui := c.subagentUIFor(id)
	client := c.client
	if len(state.State.Blocks) > 0 || ui.loading || state.SessionPath == "" || client == nil ||
		state.Status == domain.SubagentRunning {
		a.refresh()
		return
	}
	ui.loading = true
	go func() {
		messages, err := client.SessionMessages(context.Background(), state.SessionPath)
		a.update(func() {
			if c.discarded.Load() {
				return
			}
			ui.loading = false
			a.applySubagentHistory(c, id, messages, err)
			a.refresh()
		})
	}()
	a.refresh()
}

// statsEvent 报告事件是否改变上下文用量：助手回复结束或压缩结束。
func statsEvent(ev domain.Event) bool {
	switch e := ev.(type) {
	case domain.MessageEnded:
		return e.Message.Role == domain.RoleAssistant
	case domain.CompactionEnded:
		return true
	}
	return false
}

// update 在窗口未关闭时执行界面线程更新。
func (a *app) update(fn func()) {
	if a.closed.Load() || a.win == nil {
		return
	}
	a.win.Update(fn)
}

// closeClient 在后台关闭客户端，避免等待子进程退出时卡住界面线程。
func closeClient(client session.Client) {
	if client == nil {
		return
	}
	go func() { _ = client.Close() }()
}

// touchClient 记录客户端最近一次被使用；只有已附着的会话参与 LRU 与空闲回收。
func (a *app) touchClient(c *chat) {
	if c == nil || c.client == nil {
		return
	}
	a.clientClock++
	c.lastUsed = a.clientClock
	c.lastActive = time.Now()
}

// clientBusy 报告会话是否仍在工作；忙会话不参与回收，避免打断生成或扩展对话框。
func (a *app) clientBusy(c *chat) bool {
	if c == nil {
		return false
	}
	return c.connecting || c.stopping || c.waiting || c.forking ||
		c.state.Stream == domain.StreamStreaming ||
		c.state.Compacting || c.state.PendingUI != nil || c.state.Retry != nil ||
		c.promptDone != nil || c.modelDone != nil || c.pendingRename != nil ||
		len(c.queued) > 0 || c.state.Steering > 0 || c.state.FollowUp > 0 ||
		c.subagentOpenID != ""
}

// attachedChats 返回当前持有客户端的会话，草稿优先。
func (a *app) attachedChats() []*chat {
	chats := make([]*chat, 0, len(a.chats)+1)
	if a.pending != nil && a.pending.client != nil {
		chats = append(chats, a.pending)
	}
	for _, c := range a.chats {
		if c.client != nil {
			chats = append(chats, c)
		}
	}
	return chats
}

// trimClients 回收最久未使用的空闲客户端，只保留当前会话与最近使用的若干会话。
func (a *app) trimClients() {
	defer a.scheduleIdleReclaim()
	clients := a.attachedChats()
	if len(clients) <= maxIdleClients {
		return
	}
	current := a.current()
	sort.SliceStable(clients, func(i, j int) bool {
		return clients[i].lastUsed < clients[j].lastUsed
	})
	remaining := len(clients)
	for _, c := range clients {
		if remaining <= maxIdleClients {
			break
		}
		if c == current || a.clientBusy(c) {
			continue
		}
		client := c.client
		c.client = nil
		c.attached = false
		closeClient(client)
		remaining--
	}
}

// scheduleIdleReclaim 按最早到期时间安排一次性回收；没有客户端时不保留定时器。
func (a *app) scheduleIdleReclaim() {
	if a.closed.Load() || a.win == nil {
		return
	}
	if a.idleTimer != nil {
		a.idleTimer.Stop()
		a.idleTimer = nil
	}
	a.idleGen++
	gen := a.idleGen
	deadline := nextIdleDeadline(a.attachedChats())
	if deadline.IsZero() {
		return
	}
	delay := time.Until(deadline)
	if delay < 0 {
		delay = 0
	}
	a.idleTimer = time.AfterFunc(delay, func() {
		a.update(func() {
			if gen != a.idleGen {
				return
			}
			a.idleTimer = nil
			a.reclaimIdleClients(time.Now())
			a.scheduleIdleReclaim()
		})
	})
}

// nextIdleDeadline 返回最早到期的回收时间；没有已附着客户端时返回零值。
func nextIdleDeadline(chats []*chat) time.Time {
	var next time.Time
	for _, c := range chats {
		if c.lastActive.IsZero() {
			continue
		}
		deadline := c.lastActive.Add(idleClientTTL)
		if next.IsZero() || deadline.Before(next) {
			next = deadline
		}
	}
	return next
}

// reclaimIdleClients 关闭空闲超过 idleClientTTL 的客户端。
func (a *app) reclaimIdleClients(now time.Time) {
	for _, c := range a.attachedChats() {
		if a.clientBusy(c) || c.lastActive.IsZero() || now.Sub(c.lastActive) < idleClientTTL {
			continue
		}
		client := c.client
		c.client = nil
		c.attached = false
		closeClient(client)
	}
}

// dropPending 丢弃未落库草稿；附着仍在进行时由 attach 在完成后关闭客户端。
func (a *app) dropPending() {
	if a.pending == nil {
		return
	}
	a.pending.discarded.Store(true)
	a.pending.panel.CloseTerminal()
	closeClient(a.pending.client)
	a.pending = nil
}

// modelIndexOf 按 provider 与模型 ID 找到列表下标；找不到时返回 -1。
func modelIndexOf(models []session.Model, provider, modelID string) int {
	for i, model := range models {
		if model.Provider == provider && model.ID == modelID {
			return i
		}
	}
	return -1
}

// modelKey 组合 provider 与模型 ID 作为设置键。
func modelKey(provider, id string) string { return provider + "/" + id }

// rememberThinking 持久化模型对应的思考强度；level 为空时删除记录。
func (a *app) rememberThinking(model session.Model, level string) {
	if model.ID == "" {
		return
	}
	if a.thinkingByModel == nil {
		a.thinkingByModel = map[string]string{}
	}
	key := modelKey(model.Provider, model.ID)
	if level == "" {
		if _, ok := a.thinkingByModel[key]; !ok {
			return
		}
		delete(a.thinkingByModel, key)
	} else {
		if a.thinkingByModel[key] == level {
			return
		}
		a.thinkingByModel[key] = level
	}
	a.saveConfig()
}

// currentModel 返回会话当前选中的模型。
func (a *app) currentModel(c *chat) (session.Model, bool) {
	if c.model < 0 || c.model >= len(c.models) {
		return session.Model{}, false
	}
	return c.models[c.model], true
}

// pump 把客户端事件批量合并后应用进界面状态，避免逐条重建拖慢事件读取。
func (a *app) pump(c *chat, events <-chan domain.Event) {
	win := a.win
	for {
		ev, ok := <-events
		if !ok {
			return
		}
		batch := []domain.Event{ev}
		closed := false
	drain:
		for len(batch) < 512 {
			select {
			case next, ok := <-events:
				if !ok {
					closed = true
					break drain
				}
				batch = append(batch, next)
			default:
				break drain
			}
		}
		var refreshStats bool
		win.Update(func() {
			refreshStats = a.applyBatch(c, batch)
		})
		if refreshStats {
			a.update(func() {
				if client := c.client; client != nil {
					go a.loadStats(c, client)
				}
			})
		}
		if closed {
			return
		}
	}
}

// applyBatch 应用一批事件，返回是否刷新了上下文用量。
func (a *app) applyBatch(c *chat, batch []domain.Event) bool {
	a.touchClient(c)
	refreshStats := false
	for _, event := range batch {
		a.applyEvent(c, event)
		refreshStats = refreshStats || statsEvent(event)
	}
	return refreshStats
}

// applyEvent 把单个事件应用到会话状态与界面标记。
func (a *app) applyEvent(c *chat, ev domain.Event) {
	c.state = domain.Reduce(c.state, ev)
	switch e := ev.(type) {
	case domain.AgentEnded:
		c.waiting = false
		c.stopping = false
		if !e.WillRetry && !c.stopRequested && completedNormally(e.Messages) {
			a.scheduleQueuedFlush(c)
		}
		a.trimClients()
	case domain.Interrupted:
		c.waiting = false
		c.stopping = false
		a.trimClients()
	case domain.CompactionEnded:
		if len(c.queued) > 0 && !c.stopRequested {
			a.scheduleQueuedFlush(c)
		}
		a.trimClients()
	case domain.ThinkingLevelChanged:
		if model, ok := a.currentModel(c); ok {
			a.rememberThinking(model, e.Level)
		}
	case domain.MessageStarted:
		if e.Message.Role == domain.RoleUser {
			a.syncTitleFromUser(c)
		}
	}
}

// close 关闭所有会话客户端；窗口关闭后不再刷新界面。
func (a *app) close() {
	a.closed.Store(true)
	a.idleGen++
	if a.idleTimer != nil {
		a.idleTimer.Stop()
		a.idleTimer = nil
	}
	a.closePreview()
	a.dropPending()
	for _, c := range a.chats {
		c.panel.CloseTerminal()
		if c.client != nil {
			_ = c.client.Close()
		}
	}
}

// checkForUpdate 在启动后查询 GitHub 最新发布；开发构建或不可写安装会跳过。
func (a *app) checkForUpdate() {
	if !mygo.Updater.Enabled() {
		return
	}
	up, err := mygo.Updater.Check(context.Background())
	if err != nil || up == nil {
		return
	}
	a.update(func() {
		a.updateRelease = up
		a.updateVersion = up.Version
		a.refresh()
	})
}

// installUpdate 关闭 seed 子进程后安装更新并重启；失败时恢复当前会话。
func (a *app) installUpdate() {
	up := a.updateRelease
	if up == nil || a.updating.Load() {
		return
	}
	a.updating.Store(true)
	a.updateProgress = 0
	clients := a.updateClients()
	a.refresh()
	go func() {
		closeClients(clients)
		err := up.Install(context.Background(), func(downloaded, total int64) {
			if total <= 0 {
				return
			}
			progress := float64(downloaded) / float64(total)
			a.update(func() {
				a.updateProgress = progress
				a.refresh()
			})
		})
		if err != nil {
			a.update(func() {
				a.updating.Store(false)
				a.updateProgress = 0
				a.updateError = "更新失败：" + err.Error()
				for _, chat := range a.chats {
					chat.client = nil
					chat.attached = false
					chat.connecting = false
					chat.waiting = false
					chat.stopping = false
					chat.state.Stream = domain.StreamIdle
				}
				if a.pending != nil {
					a.pending.client = nil
					a.pending.attached = false
					a.pending.connecting = false
					a.pending.waiting = false
					a.pending.stopping = false
					a.pending.state.Stream = domain.StreamIdle
				}
				a.refresh()
			})
			return
		}
		mygo.App.Relaunch()
	}()
}

// updateClients 返回安装更新前需要关闭的 seed 子进程。
func (a *app) updateClients() []session.Client {
	chats := a.attachedChats()
	clients := make([]session.Client, 0, len(chats))
	for _, c := range chats {
		clients = append(clients, c.client)
	}
	return clients
}

// closeClients 并发关闭会话进程，避免串行等待每个进程的退出超时。
func closeClients(clients []session.Client) {
	var wg sync.WaitGroup
	for _, client := range clients {
		wg.Add(1)
		go func(client session.Client) {
			defer wg.Done()
			_ = client.Close()
		}(client)
	}
	wg.Wait()
}

// busy 报告会话是否正在生成或等待生成开始。
func (a *app) busy(c *chat) bool {
	return c.waiting || c.state.Stream == domain.StreamStreaming
}

// queuedMessage 是生成中排队的输入；图片原样保留，编辑或插话时一起带走。
type queuedMessage struct {
	text   string
	images []chatImage
}

// mergeQueued 把多条排队消息合成一条文本与图片列表，保持先后顺序。
func mergeQueued(messages []queuedMessage) (string, []chatImage) {
	texts := make([]string, 0, len(messages))
	var images []chatImage
	for _, message := range messages {
		if message.text != "" {
			texts = append(texts, message.text)
		}
		images = append(images, message.images...)
	}
	return strings.Join(texts, "\n\n"), images
}

// completedNormally 报告运行是否正常结束；中止与错误不触发自动发送。
func completedNormally(messages []domain.Message) bool {
	for i := len(messages) - 1; i >= 0; i-- {
		if messages[i].Role != domain.RoleAssistant {
			continue
		}
		switch messages[i].StopReason {
		case "aborted", "error":
			return false
		}
		return true
	}
	return false
}

// send 提交输入；生成中先放入本地队列，回合结束后自动发送。
func (a *app) send(c *chat, text string) {
	a.submit(c, text)
}

// submit 统一处理输入提交：本地命令先执行，生成中的消息进入本地排队区。
func (a *app) submit(c *chat, text string) {
	if a.updating.Load() {
		return
	}
	// 停止中不接受新输入，草稿留在输入框，避免消息落在已中止的回合之后。
	if c.stopping {
		return
	}
	c.stopRequested = false
	text = strings.TrimSpace(text)
	if text == "" && len(c.images) == 0 {
		return
	}
	if text != "" && a.runBuiltinCommand(c, text) {
		c.draft = ""
		if !a.closed.Load() {
			a.refresh()
		}
		return
	}
	command := false
	if text != "" {
		command = extensionCommand(c, text)
		a.recordHistory(c, text)
	}
	a.adoptPending(c)
	// 扩展命令不启动模型回合，空闲时立即发送；生成中与普通消息一样排队。
	if command && !a.busy(c) && !c.state.Compacting {
		c.draft = ""
		if c.client != nil {
			a.dispatchCommand(c, text)
			return
		}
		a.ensure(c)
		if c.connecting {
			c.pendingCommands = append(c.pendingCommands, text)
			return
		}
		c.draft = text
		return
	}
	if c.client == nil {
		if c.attached && !c.connecting {
			c.attached = false
		}
		a.ensure(c)
		if c.client == nil {
			if c.connecting {
				c.draft = ""
				if text != "" {
					if c.pendingPrompt != "" {
						c.pendingPrompt += "\n" + text
					} else {
						c.pendingPrompt = text
					}
				}
				if len(c.images) > 0 {
					c.pendingImages = append(c.pendingImages, c.images...)
					c.images = nil
				}
			}
			return
		}
	}
	images := c.images
	c.images = nil
	c.draft = ""
	if a.busy(c) || c.state.Compacting {
		c.queued = append(c.queued, queuedMessage{text: text, images: images})
		a.refresh()
		return
	}
	a.dispatchPrompt(c, text, images)
}

// steerQueued 插话发送全部排队消息；空闲时直接作为提示词发送。
func (a *app) steerQueued(c *chat) {
	if c.stopping || len(c.queued) == 0 {
		return
	}
	c.stopRequested = false
	if c.state.Compacting {
		return
	}
	messages := c.queued
	c.queued = nil
	if a.busy(c) {
		a.dispatchSteer(c, messages)
	} else {
		text, images := mergeQueued(messages)
		a.dispatchPromptWith(c, text, images, messages)
	}
	a.refresh()
}

// sendQueued 立即发送一条排队消息；生成中作为插话，空闲时作为提示词。
func (a *app) sendQueued(c *chat, index int) {
	if c.stopping || index < 0 || index >= len(c.queued) {
		return
	}
	c.stopRequested = false
	if c.state.Compacting {
		return
	}
	message := c.queued[index]
	c.queued = append(c.queued[:index], c.queued[index+1:]...)
	if a.busy(c) {
		a.dispatchSteer(c, []queuedMessage{message})
	} else {
		a.dispatchPromptWith(c, message.text, message.images, []queuedMessage{message})
	}
	a.refresh()
}

// editQueued 把排队消息放回输入框继续编辑。
func (a *app) editQueued(c *chat, index int) {
	if index < 0 || index >= len(c.queued) {
		return
	}
	message := c.queued[index]
	c.queued = append(c.queued[:index], c.queued[index+1:]...)
	if message.text != "" {
		if c.draft != "" {
			c.draft += "\n\n"
		}
		c.draft += message.text
	}
	c.images = append(c.images, message.images...)
	a.refresh()
}

// removeQueued 丢弃一条排队消息。
func (a *app) removeQueued(c *chat, index int) {
	if index < 0 || index >= len(c.queued) {
		return
	}
	c.queued = append(c.queued[:index], c.queued[index+1:]...)
	a.refresh()
}

// scheduleQueuedFlush 延迟尝试发送本地排队消息；让续跑或压缩事件先到达。
func (a *app) scheduleQueuedFlush(c *chat) {
	time.AfterFunc(queueFlushDelay, func() {
		flush := func() {
			if c.discarded.Load() {
				return
			}
			a.finishQueued(c)
		}
		// 无窗口时没有 UI 线程，直接在计时器 goroutine 完成；仅测试会走到这里。
		if a.win == nil {
			flush()
			return
		}
		a.update(flush)
	})
}

// queueFlushDelay 是 agent_end 到自动发送之间的等待，避免与 seed 的续跑或压缩抢占。
var queueFlushDelay = 150 * time.Millisecond

// finishQueued 在会话空闲且没有待投递的 seed 队列时发送本地排队消息。
func (a *app) finishQueued(c *chat) {
	if c.discarded.Load() || len(c.queued) == 0 {
		return
	}
	if a.busy(c) || c.stopping || c.stopRequested || c.state.Compacting ||
		c.state.Steering > 0 || c.state.FollowUp > 0 {
		return
	}
	messages := c.queued
	c.queued = nil
	text, images := mergeQueued(messages)
	a.dispatchPromptWith(c, text, images, messages)
	a.refresh()
}

// dispatchSteer 插话发送排队消息；失败时放回队列。
func (a *app) dispatchSteer(c *chat, messages []queuedMessage) {
	client := c.client
	if client == nil {
		c.queued = append(messages, c.queued...)
		return
	}
	text, images := mergeQueued(messages)
	c.queueWG.Add(1)
	prev := c.steerDone
	done := make(chan struct{})
	c.steerDone = done
	modelDone := c.modelDone
	go func() {
		defer c.queueWG.Done()
		defer close(done)
		if prev != nil {
			<-prev
		}
		if modelDone != nil {
			<-modelDone
		}
		err := client.Steer(context.Background(), session.Prompt{
			Text:   text,
			Images: toSessionImages(images),
		})
		if err != nil {
			a.update(func() {
				c.queued = append(messages, c.queued...)
				a.fail(c, err)
			})
		}
	}()
}

// dispatchPrompt 异步发送提示词；等待在途的模型切换，失败回到界面线程。
func (a *app) dispatchPrompt(c *chat, text string, images []chatImage) {
	a.dispatchPromptWith(c, text, images, nil)
}

// dispatchPromptWith 发送提示词；失败时把 restore 放回排队区。
func (a *app) dispatchPromptWith(c *chat, text string, images []chatImage, restore []queuedMessage) {
	client := c.client
	if client == nil {
		if len(restore) > 0 {
			c.queued = append(restore, c.queued...)
		}
		return
	}
	c.waiting = true
	done := c.modelDone
	promptDone := make(chan struct{})
	c.promptDone = promptDone
	go func() {
		if done != nil {
			<-done
		}
		err := client.Prompt(context.Background(), session.Prompt{
			Text:   text,
			Images: toSessionImages(images),
		})
		close(promptDone)
		a.update(func() {
			if c.promptDone == promptDone {
				c.promptDone = nil
			}
			if err != nil {
				c.waiting = false
				if len(restore) > 0 {
					c.queued = append(restore, c.queued...)
				}
				a.fail(c, err)
			}
		})
	}()
}

// stop 中止当前生成；等待在途提示词与排队消息发出后再 abort，失败时强制断开会话进程。
func (a *app) stop(c *chat) {
	client := c.client
	if client == nil || c.stopping {
		return
	}
	c.stopping = true
	c.stopRequested = true
	a.refresh()
	promptDone := c.promptDone
	go func() {
		if promptDone != nil {
			<-promptDone
		}
		// 等在途插话发出后再 abort；seed 在 abort 前清空队列，晚到的消息不会留下。
		c.queueWG.Wait()
		ctx, cancel := context.WithTimeout(context.Background(), abortTimeout)
		defer cancel()
		if err := client.Abort(ctx); err != nil {
			_ = client.Close()
			a.update(func() {
				if c.client == client {
					c.client = nil
				}
				c.attached = false
				c.stopping = false
				c.waiting = false
				c.state = domain.Reduce(c.state, domain.Interrupted{})
				a.fail(c, fmt.Errorf("中止失败，已断开会话进程：%w", err))
				a.refresh()
			})
			return
		}
		a.update(func() {
			if c.client != client {
				return
			}
			c.stopping = false
			c.waiting = false
			if c.state.Stream == domain.StreamStreaming {
				c.state = domain.Reduce(c.state, domain.Interrupted{})
			}
			a.refresh()
		})
	}()
}

// setModel 乐观切换模型并异步同步到 seed；按设置的偏好恢复该模型的思考强度。
func (a *app) setModel(c *chat, idx int) {
	if idx < 0 || idx >= len(c.models) {
		return
	}
	previous := c.model
	previousThinking := c.state.ThinkingLevel
	model := c.models[idx]
	preferred := a.thinkingByModel[modelKey(model.Provider, model.ID)]
	applyThinking := preferred != "" && preferred != previousThinking
	c.model = idx
	if applyThinking {
		c.state.ThinkingLevel = preferred
	}
	a.refresh()
	client := c.client
	if client == nil {
		c.pendingModel = &model
		if c.sessionPath == "" {
			c.launch = session.Launch{Provider: model.Provider, Model: model.ID}
		}
		if applyThinking {
			c.pendingThinking = preferred
		}
		return
	}
	done := make(chan struct{})
	c.modelDone = done
	go func() {
		err := client.SetModel(context.Background(), model.Provider, model.ID)
		var thinkErr error
		if err == nil && applyThinking {
			thinkErr = client.SetThinking(context.Background(), preferred)
		}
		close(done)
		a.update(func() {
			if c.modelDone == done {
				c.modelDone = nil
			}
			if err != nil {
				c.model = previous
				c.state.ThinkingLevel = previousThinking
				a.fail(c, fmt.Errorf("切换模型：%w", err))
				a.refresh()
				return
			}
			if thinkErr != nil {
				c.state.ThinkingLevel = previousThinking
				a.fail(c, fmt.Errorf("应用思考强度：%w", thinkErr))
				a.refresh()
				return
			}
			a.rememberThinking(model, c.state.ThinkingLevel)
			go a.loadStats(c, client)
		})
	}()
}

// setThinking 乐观更新思考强度并异步同步到 seed；失败回退并提示。
func (a *app) setThinking(c *chat, level string) {
	if level == "" || level == c.state.ThinkingLevel {
		return
	}
	previous := c.state.ThinkingLevel
	c.state.ThinkingLevel = level
	model, hasModel := a.currentModel(c)
	if hasModel {
		a.rememberThinking(model, level)
	}
	a.refresh()
	client := c.client
	if client == nil {
		c.pendingThinking = level
		return
	}
	c.pendingThinking = ""
	go func() {
		if err := setThinkingRemote(client, level); err != nil {
			a.update(func() {
				c.state.ThinkingLevel = previous
				if hasModel {
					a.rememberThinking(model, previous)
				}
				a.fail(c, fmt.Errorf("设置思考强度：%w", err))
				a.refresh()
			})
		}
	}()
}

// setThinkingRemote 下发思考强度；每次最多等 6 秒，超时重试一次，避免卡住首条消息。
func setThinkingRemote(client session.Client, level string) error {
	var err error
	for attempt := 0; attempt < 2; attempt++ {
		ctx, cancel := context.WithTimeout(context.Background(), 6*time.Second)
		err = client.SetThinking(ctx, level)
		cancel()
		if err == nil {
			return nil
		}
	}
	return err
}

// syncTitleFromUser 用首条用户消息同步未命名会话的标题。
func (a *app) syncTitleFromUser(c *chat) {
	if c.state.Title != "" && !placeholderTitle(c.state.Title) {
		return
	}
	for _, block := range c.state.Blocks {
		if block.Kind != domain.BlockUser {
			continue
		}
		title := titleLine(block.Text)
		if title == "" {
			return
		}
		c.title = title
		c.state.Title = title
		return
	}
}

// titleLine 取文本首个非空行，截断为标题长度。
func titleLine(text string) string {
	for _, line := range strings.Split(text, "\n") {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		runes := []rune(line)
		if len(runes) > 48 {
			return string(runes[:48]) + "…"
		}
		return line
	}
	return ""
}

// fail 把界面层错误落到转录里。
func (a *app) fail(c *chat, err error) {
	c.state = domain.Reduce(c.state, domain.NoticeRaised{Text: err.Error(), Error: true})
}

// displayTitle 优先使用会话信息事件带来的标题。
func (c *chat) displayTitle() string {
	if c.state.Title != "" {
		return c.state.Title
	}
	return c.title
}

// status 生成输入框下方的状态文本。
func (a *app) status(c *chat) string {
	label := "就绪"
	switch c.state.Stream {
	case domain.StreamStreaming:
		label = "生成中"
	case domain.StreamAborted:
		label = "已停止"
	case domain.StreamError:
		label = "出错"
	}
	if c.connecting && c.state.Stream == domain.StreamIdle {
		label = "连接中"
	}
	if c.stopping {
		label = "停止中"
	}
	if c.state.Retry != nil {
		label = fmt.Sprintf("重试 %d/%d", c.state.Retry.Attempt, c.state.Retry.MaxAttempts)
	}
	if c.state.Compacting {
		label += " · 压缩上下文"
	}
	if n := c.state.Steering; n > 0 {
		label += fmt.Sprintf(" · 转向 %d", n)
	}
	if c.state.ThinkingLevel != "" {
		label += " · thinking " + c.state.ThinkingLevel
	}
	return label
}

// Refresh 实现 panel.Host：请求重绘窗口。
func (a *app) Refresh() { a.refresh() }

// SaveConfig 实现 panel.Host：持久化桌面端设置。
func (a *app) SaveConfig() { a.saveConfig() }

// WindowSize 实现 panel.Host：返回窗口宽高，没有窗口时为零。
func (a *app) WindowSize() (int, int) {
	if a.win == nil {
		return 0, 0
	}
	return a.win.Size()
}

// Window 实现 sidebar.WorkspaceHost：对话框的父窗口。
func (a *app) Window() *mygo.Window { return a.win }

// LoadCatalog 实现 sidebar.WorkspaceHost：异步加载工作区会话。
func (a *app) LoadCatalog(workspace string) { go a.loadCatalog(workspace, false) }

// DropSessions 实现 sidebar.WorkspaceHost：关闭并移除工作区内的会话，
// 修正当前选择与草稿。
func (a *app) DropSessions(st *sidebar.State, workspace string) {
	a.ensureFallbackWorkspace(st)
	var closing []session.Client
	removed := map[string]bool{}
	kept := make([]*chat, 0, len(a.chats))
	for _, c := range a.chats {
		if c.workspace != workspace {
			kept = append(kept, c)
			continue
		}
		removed[c.id] = true
		c.panel.CloseTerminal()
		delete(st.PinnedSessions, c.id)
		delete(st.Archived, c.id)
		if c.client != nil {
			closing = append(closing, c.client)
			c.client = nil
		}
	}
	a.chats = kept
	for _, client := range closing {
		go func(client session.Client) { _ = client.Close() }(client)
	}
	if a.previewWorkspace == workspace {
		a.closePreview()
	}
	if a.pending != nil && a.pending.workspace == workspace {
		a.dropPending()
		a.pending = a.newDraftChat(st.Workspaces[0])
		a.loadDraftPreview(a.pending)
	}
	if removed[a.selected] {
		a.selected = ""
	}
	if a.selected == "" && a.pending == nil {
		if len(a.chats) > 0 {
			a.selected = a.chats[0].id
		} else {
			a.pending = a.newDraftChat(st.Workspaces[0])
		}
	}
}

// ensureFallbackWorkspace 在移除最后一个工作区时补上默认工作区。
func (a *app) ensureFallbackWorkspace(st *sidebar.State) {
	if len(st.Workspaces) > 0 {
		return
	}
	path := prepareDefaultWorkspace(a.defaultWorkspaceOverride)
	if path == "" {
		path = sidebar.NormalizeWorkspace(".")
	}
	st.RememberWorkspace(path)
}

// rememberWorkspace 记录出现过的项目（测试与内部复用）。
func (a *app) rememberWorkspace(workspace string) { a.side.RememberWorkspace(workspace) }

// resizeSidebar 按拖动增量调整侧栏宽度。
func (a *app) resizeSidebar(delta float32) { sidebar.Resize(&a.side, delta, a) }

// toggleSidebar 切换侧栏收起状态。
func (a *app) toggleSidebar() { sidebar.ToggleCollapsed(&a.side, a) }

// toggleProject 折叠或展开项目分组。
func (a *app) toggleProject(workspace string) { sidebar.ToggleProject(&a.side, workspace, a) }

// toggleProjectPin 切换项目置顶。
func (a *app) toggleProjectPin(workspace string) { sidebar.ToggleProjectPin(&a.side, workspace, a) }

// toggleShowArchived 切换项目下已归档会话的显示。
func (a *app) toggleShowArchived(workspace string) {
	sidebar.ToggleShowArchived(&a.side, workspace, a)
}

// beginProjectRename 打开项目重命名浮层。
func (a *app) beginProjectRename(workspace string) {
	sidebar.BeginProjectRename(&a.side, workspace, a)
}

// createWorkspace 新建工作区对话框。
func (a *app) createWorkspace() { sidebar.Create(a, &a.side) }

// importWorkspace 导入工作区对话框。
func (a *app) importWorkspace() { sidebar.Import(a, &a.side) }

// addWorkspace 把目录加入侧栏并加载会话。
func (a *app) addWorkspace(path string) { sidebar.Add(a, &a.side, path) }

// removeWorkspace 确认后移除工作区。
func (a *app) removeWorkspace(workspace string) { sidebar.Remove(a, &a.side, workspace) }

// saveConfig 持久化桌面端设置；默认（seed）设置段保持不动。
func (a *app) saveConfig() {
	_ = a.config.SaveDesktop(config.DesktopSettings{
		Font:              a.settings.Font,
		Workspaces:        append([]string(nil), a.side.Workspaces...),
		PinnedProjects:    sidebar.TrueKeys(a.side.PinnedProjects),
		PinnedSessions:    sidebar.TrueKeys(a.side.PinnedSessions),
		ArchivedSessions:  sidebar.TrueKeys(a.side.Archived),
		CollapsedProjects: sidebar.TrueKeys(a.side.CollapsedProjects),
		Aliases:           a.side.Aliases,
		ShowArchived:      sidebar.TrueKeys(a.side.ShowArchived),
		ThinkingByModel:   a.thinkingByModel,
		Approval:          a.approval,
		SidebarCollapsed:  a.side.Collapsed,
		SidebarWidth:      a.side.Width,
		PanelWidth:        a.panelWidth,
	})
}
