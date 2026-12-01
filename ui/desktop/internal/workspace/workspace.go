// Package workspace 定义桌面端遍历工作区文件时共享的路径规则。
package workspace

import (
	"os"
	"path/filepath"
	"strings"
)

// skipDirs 是文件树、搜索与 @ 补全共同跳过的依赖与缓存目录。
var skipDirs = map[string]bool{
	".git": true, ".venv": true, "node_modules": true, "__pycache__": true,
	".uv-cache": true, ".pytest_cache": true, ".ruff_cache": true, ".hypothesis": true,
}

// SkipDir 报告遍历工作区时是否应跳过该目录。
func SkipDir(name string) bool { return skipDirs[name] }

// ExpandHome 把 ~ 前缀展开为用户主目录；其他路径原样返回。
func ExpandHome(path string) string {
	path = strings.TrimSpace(path)
	if path == "~" || strings.HasPrefix(path, "~/") {
		if home, err := os.UserHomeDir(); err == nil {
			return filepath.Join(home, strings.TrimPrefix(path, "~"))
		}
	}
	return path
}
