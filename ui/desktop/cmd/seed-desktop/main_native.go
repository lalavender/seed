//go:build !js

// Package main 启动 seed 桌面端单窗口，并把真实 seed 子进程接入界面。
package main

import (
	"context"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"seed-desktop/internal/session"
	"seed-desktop/internal/session/rpcclient"
	"seed-desktop/internal/ui"
)

func main() {
	workspace, err := workspaceDir()
	if err != nil {
		log.Fatal(err)
	}
	command := seedCommand(workspace)
	catalog := func(ctx context.Context, dir string) ([]session.Entry, error) {
		entries, err := rpcclient.ListSessions(ctx, rpcclient.Options{Command: command, Dir: dir})
		if err != nil {
			return nil, err
		}
		out := make([]session.Entry, 0, len(entries))
		for _, entry := range entries {
			out = append(out, session.Entry{
				ID:       entry.ID,
				Path:     entry.Path,
				Title:    entry.DisplayTitle(),
				Modified: entry.Modified,
			})
		}
		return out, nil
	}
	factory := func(dir, sessionPath string, launch session.Launch) (session.Client, error) {
		return rpcclient.New(rpcclient.Options{
			Command:     command,
			Dir:         dir,
			SessionPath: sessionPath,
			Launch:      launch,
		})
	}
	if err := ui.Run(ui.Options{Factory: factory, Catalog: catalog, Workspace: workspace}); err != nil {
		log.Fatal(err)
	}
}

// seedCommand 解析 seed 启动命令：环境变量 > 项目 venv 的 Python > PATH seed > uv 回退。
func seedCommand(workspace string) []string {
	if value := strings.TrimSpace(os.Getenv("SEED_DESKTOP_SEED_COMMAND")); value != "" {
		return strings.Fields(value)
	}
	if root := seedProjectRoot(workspace); root != "" {
		if python := venvPython(root); python != "" {
			return []string{python, "-m", "coding_agent"}
		}
	}
	if _, err := exec.LookPath("seed"); err == nil {
		return []string{"seed"}
	}
	if _, err := exec.LookPath("uv"); err == nil {
		if root := seedProjectRoot(workspace); root != "" {
			return []string{"uv", "run", "--no-sync", "--project", root, "seed"}
		}
	}
	return []string{"seed"}
}

// venvPython 返回项目虚拟环境里的 Python 解释器；直接启动可避免 uv 包装进程成为孤儿。
func venvPython(root string) string {
	candidates := []string{
		filepath.Join(root, ".venv", "bin", "python"),
		filepath.Join(root, ".venv", "Scripts", "python.exe"),
	}
	for _, candidate := range candidates {
		if info, err := os.Stat(candidate); err == nil && !info.IsDir() {
			return candidate
		}
	}
	return ""
}

// seedProjectRoot 从工作区或当前目录向上查找声明 seed 脚本的 pyproject.toml。
// 用 uv 的 --project 而非 --directory 启动，保留子进程工作目录为当前工作区。
func seedProjectRoot(workspace string) string {
	if root := findSeedProject(workspace); root != "" {
		return root
	}
	if cwd, err := os.Getwd(); err == nil {
		return findSeedProject(cwd)
	}
	return ""
}

func findSeedProject(dir string) string {
	for dir != "" {
		data, err := os.ReadFile(filepath.Join(dir, "pyproject.toml"))
		if err == nil && strings.Contains(string(data), `seed = "coding_agent.__main__:cli"`) {
			return dir
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return ""
		}
		dir = parent
	}
	return ""
}

// workspaceDir 读取 SEED_DESKTOP_WORKSPACE，默认使用启动目录。
func workspaceDir() (string, error) {
	if value := strings.TrimSpace(os.Getenv("SEED_DESKTOP_WORKSPACE")); value != "" {
		return value, nil
	}
	return os.Getwd()
}
