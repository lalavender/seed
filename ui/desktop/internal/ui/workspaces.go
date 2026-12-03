package ui

import (
	"os"
	"path/filepath"
	"strings"

	"seed-desktop/internal/ui/components/sidebar"
)

// prepareDefaultWorkspace 解析并创建默认工作区 ~/.seed/workspace。
// override 非空时优先使用；无法确定或创建目录时返回空串，由调用方回退。
func prepareDefaultWorkspace(override string) string {
	path := strings.TrimSpace(override)
	if path == "" {
		home, err := os.UserHomeDir()
		if err != nil {
			return ""
		}
		path = filepath.Join(home, ".seed", "workspace")
	}
	path = sidebar.NormalizeWorkspace(path)
	if err := os.MkdirAll(path, 0o755); err != nil {
		return ""
	}
	return path
}
