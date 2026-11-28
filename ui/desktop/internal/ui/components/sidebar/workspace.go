package sidebar

import (
	"github.com/egoist/mygo"
)

// WorkspaceHost 是工作区对话框与会话清理对应用外壳的依赖。
type WorkspaceHost interface {
	Host
	// Window 返回对话框的父窗口。
	Window() *mygo.Window
	// LoadCatalog 异步加载工作区的历史会话。
	LoadCatalog(workspace string)
	// DropSessions 关闭并移除工作区内的会话，修正当前选择与草稿。
	DropSessions(st *State, workspace string)
}

// Create 选择或新建一个目录并加入工作区。
func Create(host WorkspaceHost, st *State) {
	paths, err := mygo.Dialog.Open(mygo.OpenDialogOptions{
		Parent:            host.Window(),
		Title:             "新建工作区",
		Directory:         true,
		CreateDirectories: true,
		ButtonLabel:       "创建",
		Message:           "选择或新建一个目录作为工作区",
	})
	if err != nil || len(paths) == 0 {
		return
	}
	Add(host, st, paths[0])
}

// Import 选择一个已存在的目录并加入工作区。
func Import(host WorkspaceHost, st *State) {
	paths, err := mygo.Dialog.Open(mygo.OpenDialogOptions{
		Parent:      host.Window(),
		Title:       "导入工作区",
		Directory:   true,
		ButtonLabel: "导入",
		Message:     "选择一个已存在的项目目录",
	})
	if err != nil || len(paths) == 0 {
		return
	}
	Add(host, st, paths[0])
}

// Add 把目录加入侧栏、持久化并加载会话。
func Add(host WorkspaceHost, st *State, path string) {
	workspace := NormalizeWorkspace(path)
	for _, known := range st.Workspaces {
		if known == workspace {
			st.CollapsedProjects[workspace] = false
			host.Refresh()
			return
		}
	}
	st.RememberWorkspace(workspace)
	host.SaveConfig()
	host.Refresh()
	host.LoadCatalog(workspace)
}

// Remove 确认后从侧栏与配置移除工作区；不删除磁盘文件。
func Remove(host WorkspaceHost, st *State, workspace string) {
	if len(st.Workspaces) <= 1 {
		return
	}
	result, err := mygo.Dialog.Message(mygo.MessageOptions{
		Parent:             host.Window(),
		Title:              "移除工作区",
		Message:            "确定从侧栏移除「" + st.ProjectName(workspace) + "」？磁盘上的会话文件不会被删除。",
		Buttons:            []string{"取消", "移除"},
		DefaultButton:      0,
		CancelButton:       0,
		DestructiveButtons: []int{1},
	})
	if err != nil || result.Button != 1 {
		return
	}
	RemoveNow(host, st, workspace)
}

// RemoveNow 从侧栏与配置移除工作区；不删除磁盘上的会话文件。
func RemoveNow(host WorkspaceHost, st *State, workspace string) {
	if len(st.Workspaces) <= 1 {
		return
	}
	index := -1
	for i, known := range st.Workspaces {
		if known == workspace {
			index = i
			break
		}
	}
	if index < 0 {
		return
	}
	st.Workspaces = append(st.Workspaces[:index], st.Workspaces[index+1:]...)
	delete(st.CollapsedProjects, workspace)
	delete(st.PinnedProjects, workspace)
	delete(st.ShowArchived, workspace)
	delete(st.Aliases, workspace)
	host.DropSessions(st, workspace)
	host.SaveConfig()
	host.Refresh()
}
