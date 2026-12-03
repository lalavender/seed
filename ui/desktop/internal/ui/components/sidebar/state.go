package sidebar

import (
	"path/filepath"
	"sort"

	"seed-desktop/internal/ui/components"
)

// State 是左侧面板的全部状态：工作区列表、项目树偏好、重命名与宽度。
type State struct {
	Workspaces        []string
	Width             float32
	Collapsed         bool
	CollapsedProjects map[string]bool
	PinnedProjects    map[string]bool
	PinnedSessions    map[string]bool
	Archived          map[string]bool
	ShowArchived      map[string]bool
	Aliases           map[string]string
	RenameOpen        bool
	RenameKind        string
	RenameTarget      string
	RenameDraft       string
}

// New 返回初始侧栏状态：默认宽度、空的项目偏好。
func New() State {
	return State{
		Width:             DefaultWidth,
		CollapsedProjects: map[string]bool{},
		PinnedProjects:    map[string]bool{},
		PinnedSessions:    map[string]bool{},
		Archived:          map[string]bool{},
		ShowArchived:      map[string]bool{},
		Aliases:           map[string]string{},
	}
}

// HasWorkspace 报告工作区是否仍在侧栏中。
func (s *State) HasWorkspace(workspace string) bool {
	for _, known := range s.Workspaces {
		if known == workspace {
			return true
		}
	}
	return false
}

// RememberWorkspace 记录出现过的项目；删光会话的项目仍保留在侧栏。
func (s *State) RememberWorkspace(workspace string) {
	for _, known := range s.Workspaces {
		if known == workspace {
			return
		}
	}
	s.Workspaces = append(s.Workspaces, workspace)
}

// ProjectName 返回项目的展示名：别名优先，否则取路径最后一段。
func (s *State) ProjectName(workspace string) string {
	if alias := s.Aliases[workspace]; alias != "" {
		return alias
	}
	return components.WorkspaceLabel(workspace)
}

// ChatInfo 是侧栏投影一行会话所需的最小信息。
type ChatInfo struct {
	ID        string
	Title     string
	Workspace string
	Busy      bool
}

// Projects 按工作区区分会话，项目与会话均置顶优先；空项目也保留。
func Projects(st *State, chats []ChatInfo) ([]components.Project, map[string]int) {
	projects := make([]components.Project, 0, len(st.Workspaces))
	index := make(map[string]int, len(st.Workspaces))
	for _, workspace := range st.Workspaces {
		index[workspace] = len(projects)
		projects = append(projects, components.Project{Workspace: workspace})
	}
	for _, ch := range chats {
		i, ok := index[ch.Workspace]
		if !ok {
			i = len(projects)
			index[ch.Workspace] = i
			projects = append(projects, components.Project{Workspace: ch.Workspace})
		}
		projects[i].Sessions = append(projects[i].Sessions, components.SessionItem{
			ID:       ch.ID,
			Title:    ch.Title,
			Busy:     ch.Busy,
			Pinned:   st.PinnedSessions[ch.ID],
			Archived: st.Archived[ch.ID],
		})
	}
	for i := range projects {
		project := &projects[i]
		project.Name = st.ProjectName(project.Workspace)
		project.Collapsed = st.CollapsedProjects[project.Workspace]
		project.Pinned = st.PinnedProjects[project.Workspace]
		project.ShowArchived = st.ShowArchived[project.Workspace]
		for _, session := range project.Sessions {
			if session.Archived {
				project.ArchivedCount++
			}
		}
		sort.SliceStable(project.Sessions, func(x, y int) bool {
			return project.Sessions[x].Pinned && !project.Sessions[y].Pinned
		})
	}
	sort.SliceStable(projects, func(i, j int) bool {
		if projects[i].Pinned != projects[j].Pinned {
			return projects[i].Pinned
		}
		return projects[i].Workspace < projects[j].Workspace
	})
	index = make(map[string]int, len(projects))
	for i, project := range projects {
		index[project.Workspace] = i
	}
	return projects, index
}

// TrueKeys 返回置为真的键，排序后便于稳定持久化。
func TrueKeys(flags map[string]bool) []string {
	keys := make([]string, 0, len(flags))
	for key, on := range flags {
		if on {
			keys = append(keys, key)
		}
	}
	sort.Strings(keys)
	return keys
}

// NormalizeWorkspace 返回清理后的绝对路径；无法绝对化时保留清理结果。
func NormalizeWorkspace(path string) string {
	cleaned := filepath.Clean(path)
	if abs, err := filepath.Abs(cleaned); err == nil {
		return abs
	}
	return cleaned
}
