package plugins

import (
	"os"
	"path/filepath"
	"testing"
)

func TestSelectTabRejectsOutOfRange(t *testing.T) {
	state := State{Tab: TabSkills}
	state.SelectTab(1)
	if state.Tab != TabExtensions {
		t.Fatalf("标签未切换：%v", state.Tab)
	}
	state.SelectTab(5)
	if state.Tab != TabExtensions {
		t.Fatalf("越界标签不应生效：%v", state.Tab)
	}
}

func TestSetListAndFail(t *testing.T) {
	state := State{}
	state.StartLoad()
	if !state.Loading || state.Error != "" {
		t.Fatalf("开始加载状态不符：%+v", state)
	}
	state.SetList([]Skill{{Name: "s"}}, []Extension{{Name: "e"}})
	if state.Loading || !state.Loaded || len(state.Skills) != 1 || len(state.Extensions) != 1 {
		t.Fatalf("清单状态不符：%+v", state)
	}
	state.StartLoad()
	state.Fail(os.ErrNotExist)
	if state.Loading || state.Error == "" {
		t.Fatalf("错误状态不符：%+v", state)
	}
}

func TestSplitByScope(t *testing.T) {
	skills := []Skill{
		{Name: "g1", Scope: ScopeGlobal},
		{Name: "p1", Scope: ScopeProject},
		{Name: "g2", Scope: ScopeGlobal},
	}
	global, project := splitSkills(skills)
	if len(global) != 2 || len(project) != 1 || project[0].Name != "p1" {
		t.Fatalf("技能分组不符：global=%v project=%v", global, project)
	}
	extensions := []Extension{
		{Name: "p1", Scope: ScopeProject},
		{Name: "g1", Scope: ScopeGlobal},
	}
	extGlobal, extProject := splitExtensions(extensions)
	if len(extGlobal) != 1 || len(extProject) != 1 {
		t.Fatalf("扩展分组不符：global=%v project=%v", extGlobal, extProject)
	}
}

func TestDisplayPathUsesHomePrefix(t *testing.T) {
	home, err := os.UserHomeDir()
	if err != nil || home == "" {
		t.Skip("无法确定用户主目录")
	}
	path := filepath.Join(home, "skills", "pdf", "SKILL.md")
	if got := displayPath(path); got != "~/skills/pdf/SKILL.md" {
		t.Fatalf("displayPath = %q", got)
	}
	if got := displayPath("/tmp/x"); got != "/tmp/x" {
		t.Fatalf("外部路径不应缩短：%q", got)
	}
}
