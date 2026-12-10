package ui

import (
	"os"
	"runtime"
	"strings"

	"github.com/egoist/mygo"
	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components"
	chatui "seed-desktop/internal/ui/components/chat"
	panelui "seed-desktop/internal/ui/components/panel"
	sessionui "seed-desktop/internal/ui/components/session"
	sideui "seed-desktop/internal/ui/components/sidebar"
	"seed-desktop/internal/ui/plugins"
	"seed-desktop/internal/ui/settings"
)

// view 是窗口入口，布局交给 layout。
func (a *app) view(c *myui.Context) {
	a.layout(c)
}

// layout 构建整窗布局：设置页，或项目侧栏 +（会话、插件页）+ 重命名浮层。
func (a *app) layout(c *myui.Context) {
	if a.updateError != "" {
		c.AddToast(myui.Toast{Title: a.updateError, Type: "error"})
		a.updateError = ""
	}
	p := components.NewPalette(c.Theme())
	if a.settings.Open {
		settings.Page(c, a.settingsView(p))
		return
	}
	s := a.current()
	if s == nil {
		if a.plugins.Open {
			plugins.Page(c, a.pluginView(p, false))
		}
		return
	}
	// 渲染只读本地会话文件；RPC 进程等首次发送时再起。
	a.loadHistory(s)
	a.drainNotices(c, s)
	a.syncMarkdown(p)
	m := a.model(s, p)
	if !a.plugins.Open {
		c.OnWindowShortcut(myui.Cmd, myui.KeyUp, func() { sessionui.ToTurn(&s.jump, -1); a.refresh() })
		c.OnWindowShortcut(myui.Cmd, myui.KeyDown, func() { sessionui.ToTurn(&s.jump, 1); a.refresh() })
		c.OnWindowShortcut(myui.Cmd, myui.KeyHome, func() { sessionui.ToTop(&s.jump); a.refresh() })
		c.OnWindowShortcut(myui.Cmd, myui.KeyEnd, func() { sessionui.ToLatest(&s.jump); a.refresh() })
		c.OnWindowShortcut(myui.Cmd, myui.KeyP, func() { panelui.ShowFiles(&s.panel, a) })
		c.OnWindowShortcut(myui.Ctrl, myui.KeyBackquote, func() { panelui.OpenTerminal(&s.panel, s.workspace, a) })
	}
	myui.Column(c).Fill().Font(a.settings.Font).Children(func() {
		myui.Row(c).Fill().Padding(5).Background(p.Frame()).Children(func() {
			sideui.Sidebar(c, m)
			sideui.Splitter(c, m)
			main := myui.Column(c).Grow(1).FillHeight().
				Background(p.Background()).Radius(12).Border(1, p.Border())
			main.Children(func() {
				if a.plugins.Open {
					plugins.Page(c, a.pluginView(p, true))
					return
				}
				if s.subagentOpenID != "" && m.Current.Subagent != nil {
					chatui.SubagentPage(c, m)
					return
				}
				chatui.Header(c, m)
				body := myui.Row(c).Grow(1).FillWidth()
				body.Children(func() {
					chatui.MessageRail(c, m)
					center := myui.Column(c).Grow(1).FillHeight()
					center.Children(func() {
						chatui.Transcript(c, m)
						chatui.Composer(c, m)
					})
				})
			})
			panelui.Splitter(c, m)
			panelui.View(c, m)
		})
		if m.Rename != nil {
			sideui.RenameDialog(c, m)
		}
	})
}

// pluginView 投影插件页视图；embedded 为真时渲染在会话主区域并保留侧栏。
func (a *app) pluginView(p components.Palette, embedded bool) plugins.View {
	return plugins.View{
		Palette:    p,
		Font:       a.settings.Font,
		Embedded:   embedded,
		State:      a.plugins,
		OnClose:    a.closePlugins,
		OnSelect:   a.selectPluginTab,
		OnRefresh:  a.loadPlugins,
		OnAddSkill: a.addSkill,
		OnToggleSkill: func(path string, enabled bool) {
			a.setPluginEnabled(session.PluginKindSkill, path, enabled)
		},
		OnDeleteSkill: func(path, name string) {
			a.deletePlugin(session.PluginKindSkill, path, name)
		},
		OnToggleExtension: func(path string, enabled bool) {
			a.setPluginEnabled(session.PluginKindExtension, path, enabled)
		},
		OnDeleteExtension: func(path, name string) {
			a.deletePlugin(session.PluginKindExtension, path, name)
		},
	}
}

// model 把 app 状态与动作投影为组件只读模型。
func (a *app) model(s *chat, p components.Palette) components.Model {
	rows := components.TranscriptRows(s.state.Blocks)
	sessionui.Handle(&s.jump, rows, &s.list, s.expanded)
	projects, projectIndex := a.projects()
	active := projectIndex[s.workspace]
	a.activeProject = s.workspace
	var rename *components.RenameState
	if a.side.RenameOpen {
		title := "重命名会话"
		if a.side.RenameKind == "project" {
			title = "重命名项目"
		}
		rename = &components.RenameState{Title: title, Draft: &a.side.RenameDraft}
	}
	selectedID := a.selected
	if a.pending != nil {
		selectedID = ""
	}
	panel := panelui.ViewOf(&s.panel, s.workspace, a.panelWidth, a.side.Width, a.side.Collapsed, a)
	return components.Model{
		Palette:           p,
		Markdown:          &a.md,
		Theme:             a.theme,
		ModelLabels:       modelLabelsFor(s),
		Projects:          projects,
		ActiveProject:     active,
		SelectedSessionID: selectedID,
		SidebarCollapsed:  a.side.Collapsed,
		SidebarWidth:      a.side.Width,
		UpdateVersion:     a.updateVersion,
		Updating:          a.updating.Load(),
		UpdateProgress:    a.updateProgress,
		Rename:            rename,
		Current: components.SessionView{
			ID:            s.id,
			Title:         s.displayTitle(),
			Workspace:     s.workspace,
			Archived:      a.side.Archived[s.id],
			Manageable:    a.pending != s,
			ModelIndex:    s.model,
			ThinkingLevel: s.state.ThinkingLevel,
			Draft:         &s.draft,
			Cursor:        s.cursor,
			PendingCursor: s.pendingCursor,
			Busy:          a.busy(s),
			Stopping:      s.stopping,
			Compacting:    s.state.Compacting,
			Status:        a.status(s),
			Approval:      a.approval,
			Rows:          rows,
			Commands:      s.commands,
			Slash:         a.slashView(s),
			Mention:       a.mentionView(s),
			Images:        pendingImages(s.images),
			Queued:        queuedView(s.queued),
			Queue:         &s.queueList,
			Expanded:      s.expanded,
			List:          &s.list,
			Turns:         sessionui.TurnsFromRows(rows),
			Rail:          &s.rail,
			Usage:         s.usage,
			Panel:         panel,
			Goal:          s.state.ExtensionStatus["goal"],
			Subagents:     s.subagentsView(),
			Subagent:      s.subagentView(),
			Compact:       panelui.CompactChat(panel, a.side.Width, a.side.Collapsed, a),
			Latest:        !s.list.AtEnd(),
		},
		Actions: components.Actions{
			NewSession: func() {
				a.plugins.Close()
				a.newSession()
			},
			SelectSession: a.selectSession,
			OpenProject: func(index int) {
				if index < 0 || index >= len(projects) {
					return
				}
				a.plugins.Close()
				project := projects[index]
				if project.Workspace != a.activeProject {
					a.selected = firstVisibleSession(project, a.side.Archived)
				}
				a.side.CollapsedProjects[project.Workspace] = false
				if a.side.Collapsed {
					a.side.Collapsed = false
					a.saveConfig()
				}
				a.refresh()
			},
			ToggleProject: func(index int) {
				if index >= 0 && index < len(projects) {
					a.toggleProject(projects[index].Workspace)
				}
			},
			NewSessionInProject: func(index int) {
				if index >= 0 && index < len(projects) {
					a.plugins.Close()
					workspace := projects[index].Workspace
					a.side.CollapsedProjects[workspace] = false
					a.startPending(workspace)
				}
			},
			ToggleProjectPin: func(index int) {
				if index >= 0 && index < len(projects) {
					a.toggleProjectPin(projects[index].Workspace)
				}
			},
			BeginProjectRename: func(index int) {
				if index >= 0 && index < len(projects) {
					a.beginProjectRename(projects[index].Workspace)
				}
			},
			ToggleShowArchived: func(index int) {
				if index >= 0 && index < len(projects) {
					a.toggleShowArchived(projects[index].Workspace)
				}
			},
			NewWorkspace:    a.createWorkspace,
			ImportWorkspace: a.importWorkspace,
			RemoveWorkspace: func(index int) {
				if index >= 0 && index < len(projects) {
					a.removeWorkspace(projects[index].Workspace)
				}
			},
			ToggleSessionPin:     a.toggleSessionPin,
			BeginSessionRename:   a.beginSessionRename,
			ToggleSessionArchive: a.toggleSessionArchive,
			DeleteSession:        a.deleteSession,
			ExportSession:        a.exportSession,
			ConfirmRename:        a.confirmRename,
			CancelRename:         a.cancelRename,
			Send: func(text string) {
				a.send(s, text)
			},
			SteerQueued: func() {
				a.steerQueued(s)
			},
			EditQueued: func(index int) {
				a.editQueued(s, index)
			},
			RemoveQueued: func(index int) {
				a.removeQueued(s, index)
			},
			SendQueued: func(index int) {
				a.sendQueued(s, index)
			},
			Stop: func() {
				a.stop(s)
			},
			SetModel: func(index int) {
				a.setModel(s, index)
			},
			SetThinking: func(level string) {
				a.setThinking(s, level)
			},
			InsertCommand: func(name string) {
				a.insertCommand(s, name)
			},
			EnsureCommands: func() {
				a.ensureCommands(s)
			},
			SetCursor: func(pos int) {
				a.setCursor(s, pos)
			},
			History: func(text string, delta int, atStart bool) (string, bool) {
				return a.navigateHistory(s, text, delta, atStart)
			},
			MoveSlash: func(text string, delta int) {
				a.moveSlash(s, text, delta)
			},
			PickSlash: func(text string) string {
				return a.pickSlash(s, text)
			},
			DismissSlash: func(text string) {
				a.dismissSlash(s, text)
			},
			PickMention: func(text string, index int) string {
				return a.pickMention(s, text, index)
			},
			MoveMention: func(text string, delta int) {
				a.moveMention(s, text, delta)
			},
			DismissMention: func(text string) {
				a.dismissMention(s, text)
			},
			SetApproval: func(mode string) {
				a.setApproval(mode)
			},
			Copy: func(text string) {
				mygo.Clipboard.WriteText(text)
			},
			CopyReply: func(id string) {
				mygo.Clipboard.WriteText(sessionui.ReplyText(s.state.Blocks, id))
			},
			ForkReply: func(id string) {
				a.forkReply(s, id)
			},
			AttachFiles: func() {
				paths, err := mygo.Dialog.Open(mygo.OpenDialogOptions{
					Parent:   a.win,
					Title:    "添加文件",
					Multiple: true,
				})
				if err != nil || len(paths) == 0 {
					return
				}
				for _, path := range paths {
					if s.draft != "" {
						s.draft += " "
					}
					s.draft += path
				}
				a.refresh()
			},
			AttachImages: func() {
				a.attachImages(s)
			},
			PasteImage: func() bool {
				return a.pasteImage(s)
			},
			RemoveImage: func(index int) {
				a.removeImage(s, index)
			},
			SetTheme:         a.setTheme,
			ToggleSidebar:    a.toggleSidebar,
			ResizeSidebar:    a.resizeSidebar,
			EndSidebarResize: a.saveConfig,
			OpenSettings:     a.openSettings,
			OpenPlugins:      a.openPlugins,
			OpenSubagent: func(id string) {
				a.openSubagent(s, id)
			},
			CloseSubagent: func() {
				s.subagentOpenID = ""
				a.refresh()
			},
			InstallUpdate: a.installUpdate,
			JumpBlock: func(id string) {
				sessionui.ToBlock(&s.jump, id)
				a.refresh()
			},
			PreviousTurn: func() {
				sessionui.ToTurn(&s.jump, -1)
				a.refresh()
			},
			NextTurn: func() {
				sessionui.ToTurn(&s.jump, 1)
				a.refresh()
			},
			JumpTop: func() {
				sessionui.ToTop(&s.jump)
				a.refresh()
			},
			JumpLatest: func() {
				sessionui.ToLatest(&s.jump)
				a.refresh()
			},
			RunGoalCommand: func(text string) { a.runGoalCommand(s, text) },
			TogglePanel:    func() { panelui.Toggle(&s.panel, a) },
			ShowPanelHome:  func() { panelui.ShowHome(&s.panel, a) },
			ShowPanelFiles: func() { panelui.ShowFiles(&s.panel, a) },
			TogglePanelDir: func(path string) { panelui.ToggleDir(&s.panel, path, a) },
			OpenPanelFile:  func(path string) { panelui.OpenFile(&s.panel, path, a) },
			RefreshPanel:   func() { panelui.RefreshTree(&s.panel, a) },
			OpenTerminal:   func() { panelui.OpenTerminal(&s.panel, s.workspace, a) },
			ResizePanel:    func(delta float32) { panelui.Resize(&a.panelWidth, &s.panel, delta, a) },
			EndPanelResize: a.saveConfig,
		},
	}
}

// projects 把侧栏状态与会话投影为项目树；具体排序与偏好由 sidebar 包处理。
func (a *app) projects() ([]components.Project, map[string]int) {
	infos := make([]sideui.ChatInfo, 0, len(a.chats))
	for _, ch := range a.chats {
		infos = append(infos, sideui.ChatInfo{
			ID:        ch.id,
			Title:     ch.displayTitle(),
			Workspace: ch.workspace,
			Busy:      a.busy(ch),
		})
	}
	return sideui.Projects(&a.side, infos)
}

func firstVisibleSession(project components.Project, archived map[string]bool) string {
	for _, session := range project.Sessions {
		if !archived[session.ID] {
			return session.ID
		}
	}
	if len(project.Sessions) > 0 {
		return project.Sessions[0].ID
	}
	return ""
}

// modelLabelsFor 把会话模型投影为下拉标签；同名模型附带 provider 区分。
func modelLabelsFor(c *chat) []string {
	if len(c.models) == 0 {
		return []string{"模型"}
	}
	counts := map[string]int{}
	for _, model := range c.models {
		counts[modelName(model)]++
	}
	labels := make([]string, len(c.models))
	for i, model := range c.models {
		label := modelName(model)
		if counts[label] > 1 {
			label += " · " + model.Provider
		}
		labels[i] = label
	}
	return labels
}

// modelName 返回模型的展示名，缺名时退回 ID。
func modelName(model session.Model) string {
	if model.Name != "" {
		return model.Name
	}
	return model.ID
}

// subagentsView 投影当前会话的全部子agent，供标题栏显示徽标与菜单。
func (s *chat) subagentsView() []components.SubagentView {
	if len(s.state.Subagents) == 0 {
		return nil
	}
	views := make([]components.SubagentView, len(s.state.Subagents))
	for i, sub := range s.state.Subagents {
		views[i] = s.subagentViewOf(sub)
	}
	return views
}

// subagentViewOf 把一个子agent 投影为只读视图，并解析模型显示名。
func (s *chat) subagentViewOf(sub domain.SubagentState) components.SubagentView {
	return components.SubagentView{
		ID:          sub.ID,
		Description: sub.Description,
		Status:      sub.Status,
		Error:       sub.Error,
		ModelLabel:  s.subagentModelLabel(sub),
	}
}

// subagentModelLabel 解析子agent 的模型显示名：先按 provider/id 在父会话模型列表里
// 找同一个模型，找不到用 live 事件带的名字，再退回 id。
func (s *chat) subagentModelLabel(sub domain.SubagentState) string {
	if sub.ModelProvider != "" || sub.ModelID != "" {
		if index := modelIndexOf(s.models, sub.ModelProvider, sub.ModelID); index >= 0 {
			return modelName(s.models[index])
		}
	}
	if sub.ModelName != "" {
		return sub.ModelName
	}
	return sub.ModelID
}

// subagentView 投影当前打开的子agent 详情；没有打开或 ID 已不存在时为 nil。
func (s *chat) subagentView() *components.SubagentView {
	if s.subagentOpenID == "" {
		return nil
	}
	state, ok := s.subagentState(s.subagentOpenID)
	if !ok {
		return nil
	}
	ui := s.subagentUIFor(state.ID)
	view := s.subagentViewOf(state)
	view.Loading = ui.loading
	view.Blocks = state.State.Blocks
	view.List = &ui.list
	view.Expanded = ui.expanded
	return &view
}

// subagentState 按 ID 返回子agent 状态；不存在时返回 false。
func (s *chat) subagentState(id string) (domain.SubagentState, bool) {
	for _, sub := range s.state.Subagents {
		if sub.ID == id {
			return sub, true
		}
	}
	return domain.SubagentState{}, false
}

// subagentUIFor 返回子agent 的界面状态，首次访问时创建。
func (s *chat) subagentUIFor(id string) *subagentUI {
	if s.subagentUI == nil {
		s.subagentUI = map[string]*subagentUI{}
	}
	ui, ok := s.subagentUI[id]
	if !ok {
		ui = &subagentUI{expanded: map[string]bool{}}
		s.subagentUI[id] = ui
	}
	return ui
}

// queuedView 把本地排队消息投影为组件只读视图。
func queuedView(queued []queuedMessage) []components.QueuedMessage {
	if len(queued) == 0 {
		return nil
	}
	items := make([]components.QueuedMessage, len(queued))
	for i, message := range queued {
		items[i] = components.QueuedMessage{Text: message.text, ImageCount: len(message.images)}
	}
	return items
}

// settingsView 把设置页需要的数据与动作投影为只读视图。
func (a *app) settingsView(p components.Palette) settings.View {
	builtinFonts, systemFonts := a.fontChoices()
	catalog, providers := a.settingsCatalog()
	var form *settings.CustomForm
	if a.modelFormOpen {
		form = &a.modelForm
	}
	return settings.View{
		Palette:        p,
		State:          a.settings,
		BuiltinFonts:   builtinFonts,
		SystemFonts:    systemFonts,
		FontQuery:      &a.settings.FontQuery,
		SystemFontList: &a.settingsFontList,
		OnClose:        a.closeSettings,
		OnSelect:       a.selectSettingsCategory,
		OnFont:         a.setUIFont,
		Version:        a.version,
		Platform:       platformLabel(),
		ConfigPath:     displayConfigPath(a.config.Path),

		Catalog:        catalog,
		Providers:      providers,
		CatalogLoading: a.modelCatalogLoading,
		CatalogError:   a.modelCatalogError,
		CatalogQuery:   &a.modelCatalogQuery,
		CatalogFilter:  &a.modelCatalogProvider,
		CatalogList:    &a.modelCatalogList,
		OnModel:        a.selectCatalogModel,
		OnThinking:     a.settingsThinking,

		Custom:         a.effectiveCatalog().Custom,
		CustomTesting:  a.modelTesting,
		CustomResults:  a.modelTestResults,
		CustomForm:     form,
		FormBusy:       a.modelFormBusy,
		FormTesting:    a.modelFormTesting,
		FormError:      a.modelFormError,
		FormResult:     a.modelFormResult,
		OnAddCustom:    a.addCustomModel,
		OnAddModel:     a.addCustomModelTo,
		OnEditCustom:   a.editCustomModel,
		OnSaveCustom:   a.saveCustomModel,
		OnCancelCustom: a.cancelCustomModel,
		OnDeleteCustom: a.deleteCustomProvider,
		OnTestCustom:   a.testCustomModel,
	}
}

// settingsCatalog 把会话目录投影为模型行与供应商筛选项。
func (a *app) settingsCatalog() ([]settings.CatalogModel, []settings.CatalogProvider) {
	catalog := a.effectiveCatalog()
	currentProvider, currentID := "", ""
	c := a.current()
	if c != nil {
		if model, ok := a.currentModel(c); ok {
			currentProvider, currentID = model.Provider, model.ID
		}
	}
	providerNames := map[string]string{}
	for _, provider := range catalog.Providers {
		if provider.Name != "" {
			providerNames[provider.ID] = provider.Name
		}
	}
	thinkingFor := func(provider, id string) string {
		level := a.thinkingByModel[modelKey(provider, id)]
		if provider == currentProvider && id == currentID && c != nil && c.state.ThinkingLevel != "" {
			level = c.state.ThinkingLevel
		}
		if level == "" {
			level = "off"
		}
		return level
	}
	rows := make([]settings.CatalogModel, 0, len(catalog.Models))
	seen := map[string]bool{}
	add := func(provider, providerName, id, name, api string, contextWindow, maxTokens int, reasoning, configured, builtIn bool) {
		if id == "" || seen[modelKey(provider, id)] {
			return
		}
		seen[modelKey(provider, id)] = true
		if providerName == "" {
			providerName = providerNames[provider]
		}
		if providerName == "" {
			providerName = provider
		}
		rows = append(rows, settings.CatalogModel{
			Provider:      provider,
			ProviderName:  providerName,
			ID:            id,
			Name:          name,
			API:           api,
			ContextWindow: contextWindow,
			MaxTokens:     maxTokens,
			Reasoning:     reasoning,
			Configured:    configured,
			BuiltIn:       builtIn,
			Current:       provider == currentProvider && id == currentID,
			Thinking:      thinkingFor(provider, id),
		})
	}
	for _, model := range catalog.Models {
		add(model.Provider, model.ProviderName, model.ID, model.Name, model.API,
			model.ContextWindow, model.MaxTokens, model.Reasoning, model.Configured, model.BuiltIn)
	}
	for _, provider := range catalog.Custom {
		for _, model := range provider.Models {
			add(provider.ID, provider.Name, model.ID, model.Name, provider.API,
				model.ContextWindow, model.MaxTokens, model.Reasoning, provider.HasAPIKey, false)
		}
	}
	counts := map[string]int{}
	names := map[string]string{}
	for _, row := range rows {
		counts[row.Provider]++
		if names[row.Provider] == "" {
			names[row.Provider] = row.ProviderName
		}
	}
	providers := make([]settings.CatalogProvider, 0, len(counts))
	seenProvider := map[string]bool{}
	for _, provider := range catalog.Providers {
		count := counts[provider.ID]
		if count == 0 || seenProvider[provider.ID] {
			continue
		}
		name := provider.Name
		if name == "" {
			name = names[provider.ID]
		}
		if name == "" {
			name = provider.ID
		}
		providers = append(providers, settings.CatalogProvider{ID: provider.ID, Name: name, Count: count})
		seenProvider[provider.ID] = true
	}
	for _, row := range rows {
		if seenProvider[row.Provider] {
			continue
		}
		name := names[row.Provider]
		if name == "" {
			name = row.Provider
		}
		providers = append(providers, settings.CatalogProvider{ID: row.Provider, Name: name, Count: counts[row.Provider]})
		seenProvider[row.Provider] = true
	}
	return rows, providers
}

// platformLabel 返回关于页展示的系统与架构。
func platformLabel() string {
	name := runtime.GOOS
	switch runtime.GOOS {
	case "darwin":
		name = "macOS"
	case "windows":
		name = "Windows"
	case "linux":
		name = "Linux"
	}
	return name + " · " + runtime.GOARCH
}

// displayConfigPath 把用户主目录缩写为 ~。
func displayConfigPath(path string) string {
	if path == "" {
		return "未找到配置文件"
	}
	home, err := os.UserHomeDir()
	if err == nil && (path == home || strings.HasPrefix(path, home+string(os.PathSeparator))) {
		return "~" + strings.TrimPrefix(path, home)
	}
	return path
}
