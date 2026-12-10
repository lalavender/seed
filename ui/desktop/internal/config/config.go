// Package config 读写桌面端的用户配置。
package config

import (
	"encoding/json"
	"os"
	"path/filepath"
)

// Settings 是完整配置：桌面端设置与默认（seed）设置分区存放。
type Settings struct {
	Desktop DesktopSettings            `json:"desktop"`
	Default map[string]json.RawMessage `json:"default,omitempty"`
}

// DesktopSettings 是桌面端自身的界面、工作区与侧栏状态。
type DesktopSettings struct {
	Font              string            `json:"font,omitempty"`
	Workspaces        []string          `json:"workspaces,omitempty"`
	PinnedProjects    []string          `json:"pinnedProjects,omitempty"`
	PinnedSessions    []string          `json:"pinnedSessions,omitempty"`
	ArchivedSessions  []string          `json:"archivedSessions,omitempty"`
	CollapsedProjects []string          `json:"collapsedProjects,omitempty"`
	Aliases           map[string]string `json:"aliases,omitempty"`
	ShowArchived      []string          `json:"showArchived,omitempty"`
	ThinkingByModel   map[string]string `json:"thinkingByModel,omitempty"`
	Approval          string            `json:"approval,omitempty"`
	SidebarCollapsed  bool              `json:"sidebarCollapsed,omitempty"`
	SidebarWidth      float32           `json:"sidebarWidth,omitempty"`
	PanelWidth        float32           `json:"panelWidth,omitempty"`
}

// Store 指向一个配置文件；Path 为空时读写都视为无配置。
// LegacyPath 是旧版路径，只在新文件缺失时读取。
type Store struct {
	Path       string
	LegacyPath string
}

// Default 返回 ~/.seed/desktop.json；旧版用户配置目录仅作为读取回退。
func Default() Store {
	home, err := os.UserHomeDir()
	if err != nil {
		return Store{}
	}
	legacy := ""
	if dir, err := os.UserConfigDir(); err == nil {
		legacy = filepath.Join(dir, "seed-desktop", "settings.json")
	}
	return Store{
		Path:       filepath.Join(home, ".seed", "desktop.json"),
		LegacyPath: legacy,
	}
}

// Load 读取配置；新文件缺失时回退到旧路径，文件缺失或无法解析时返回零值。
func (s Store) Load() Settings {
	if s.Path == "" {
		return Settings{}
	}
	data, err := os.ReadFile(s.Path)
	if err != nil && os.IsNotExist(err) && s.LegacyPath != "" {
		data, err = os.ReadFile(s.LegacyPath)
	}
	if err != nil {
		return Settings{}
	}
	var settings Settings
	if err := json.Unmarshal(data, &settings); err != nil {
		return Settings{}
	}
	return settings
}

// Save 覆盖写入配置，必要时创建目录。
func (s Store) Save(settings Settings) error {
	if s.Path == "" {
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(s.Path), 0o755); err != nil {
		return err
	}
	data, err := json.MarshalIndent(settings, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(s.Path, append(data, '\n'), 0o644)
}

// SaveDesktop 只更新 desktop 段，保留文件中的默认（seed）设置。
func (s Store) SaveDesktop(desktop DesktopSettings) error {
	settings := s.Load()
	settings.Desktop = desktop
	return s.Save(settings)
}
