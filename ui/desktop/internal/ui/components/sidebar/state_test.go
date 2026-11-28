package sidebar

import (
	"path/filepath"
	"testing"
)

func TestRememberWorkspaceDeduplicates(t *testing.T) {
	st := New()
	st.RememberWorkspace("/a")
	st.RememberWorkspace("/a")
	st.RememberWorkspace("/b")
	if len(st.Workspaces) != 2 || st.Workspaces[0] != "/a" || st.Workspaces[1] != "/b" {
		t.Fatalf("工作区去重不符：%v", st.Workspaces)
	}
}

func TestProjectNameUsesAlias(t *testing.T) {
	st := New()
	if got := st.ProjectName("~/Documents/my-pi"); got != "my-pi" {
		t.Fatalf("默认项目名 = %q", got)
	}
	st.Aliases["~/Documents/my-pi"] = "别名"
	if got := st.ProjectName("~/Documents/my-pi"); got != "别名" {
		t.Fatalf("别名应优先：%q", got)
	}
}

func TestProjectsOrderingAndBadges(t *testing.T) {
	st := New()
	st.Workspaces = []string{"/b", "/a"}
	st.PinnedProjects["/b"] = true
	st.CollapsedProjects["/a"] = true
	st.PinnedSessions["s2"] = true
	st.Archived["s3"] = true
	chats := []ChatInfo{
		{ID: "s1", Title: "一", Workspace: "/a"},
		{ID: "s2", Title: "二", Workspace: "/a"},
		{ID: "s3", Title: "三", Workspace: "/a"},
	}
	projects, index := Projects(&st, chats)
	if len(projects) != 2 {
		t.Fatalf("项目数 = %d", len(projects))
	}
	// 置顶项目在前。
	if projects[0].Workspace != "/b" || !projects[0].Pinned {
		t.Fatalf("置顶项目应排在最前：%+v", projects[0])
	}
	group := projects[index["/a"]]
	if !group.Collapsed || group.ArchivedCount != 1 {
		t.Fatalf("项目偏好未投影：%+v", group)
	}
	// 置顶会话在前。
	if group.Sessions[0].ID != "s2" || !group.Sessions[0].Pinned {
		t.Fatalf("置顶会话应排最前：%+v", group.Sessions)
	}
	archived := false
	for _, session := range group.Sessions {
		if session.ID == "s3" && session.Archived {
			archived = true
		}
	}
	if !archived {
		t.Fatalf("归档标记不符：%+v", group.Sessions)
	}
}

func TestTrueKeysSorted(t *testing.T) {
	keys := TrueKeys(map[string]bool{"b": true, "a": true, "c": false})
	if len(keys) != 2 || keys[0] != "a" || keys[1] != "b" {
		t.Fatalf("TrueKeys = %v", keys)
	}
}

func TestNormalizeWorkspace(t *testing.T) {
	dir := t.TempDir()
	got := NormalizeWorkspace(dir + "/sub/..")
	want, _ := filepath.Abs(dir)
	if got != want {
		t.Fatalf("NormalizeWorkspace = %q，期望 %q", got, want)
	}
}
