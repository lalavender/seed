package sidebar

// ToggleProject 折叠或展开一个项目分组。
func ToggleProject(st *State, workspace string, host Host) {
	st.CollapsedProjects[workspace] = !st.CollapsedProjects[workspace]
	host.SaveConfig()
	host.Refresh()
}

// ToggleProjectPin 切换项目置顶。
func ToggleProjectPin(st *State, workspace string, host Host) {
	st.PinnedProjects[workspace] = !st.PinnedProjects[workspace]
	host.SaveConfig()
	host.Refresh()
}

// ToggleShowArchived 切换项目下已归档会话的显示。
func ToggleShowArchived(st *State, workspace string, host Host) {
	st.ShowArchived[workspace] = !st.ShowArchived[workspace]
	host.SaveConfig()
	host.Refresh()
}

// BeginProjectRename 打开项目重命名浮层，草稿为当前项目名。
func BeginProjectRename(st *State, workspace string, host Host) {
	st.RenameOpen = true
	st.RenameKind = "project"
	st.RenameTarget = workspace
	st.RenameDraft = st.ProjectName(workspace)
	host.Refresh()
}
