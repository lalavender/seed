//go:build !js

// Package main 启动 seed 桌面端单窗口，并把真实 seed 子进程接入界面。
package main

import (
	"context"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"

	"github.com/egoist/mygo"

	"seed-desktop/internal/session"
	"seed-desktop/internal/session/rpcclient"
	"seed-desktop/internal/ui"
)

// maxCatalogScans 是启动与刷新时同时运行的 catalog 子进程上限。
// 每次扫描都要新起一个 Python 进程，工作区多时并发启动会抬高内存峰值。
const maxCatalogScans = 2

func main() {
	launchDir, err := workspaceDir()
	if err != nil {
		log.Fatal(err)
	}
	command := seedCommand(launchDir)
	env := seedEnv()
	catalog := limitCatalog(func(ctx context.Context, dir string) ([]session.Entry, error) {
		entries, err := rpcclient.ListSessions(ctx, rpcclient.Options{Command: command, Dir: dir, Env: env})
		if err != nil {
			return nil, err
		}
		out := make([]session.Entry, 0, len(entries))
		for _, entry := range entries {
			modelProvider, modelID := "", ""
			if entry.Model != nil {
				modelProvider, modelID = entry.Model.Provider, entry.Model.ID
			}
			out = append(out, session.Entry{
				ID:                entry.ID,
				Path:              entry.Path,
				Title:             entry.DisplayTitle(),
				ParentSessionPath: entry.ParentSessionPath,
				ParentSessionKind: entry.ParentSessionKind,
				Status:            entry.Status,
				ModelProvider:     modelProvider,
				ModelID:           modelID,
				Modified:          entry.Modified,
			})
		}
		return out, nil
	}, maxCatalogScans)
	factory := func(dir, sessionPath string, launch session.Launch) (session.Client, error) {
		return rpcclient.New(rpcclient.Options{
			Command:     command,
			Dir:         dir,
			SessionPath: sessionPath,
			Launch:      launch,
			Env:         env,
		})
	}
	explicitWorkspace := strings.TrimSpace(os.Getenv("SEED_DESKTOP_WORKSPACE"))
	if err := ui.Run(ui.Options{Factory: factory, Catalog: catalog, Workspace: explicitWorkspace}); err != nil {
		log.Fatal(err)
	}
}

// limitCatalog 给 catalog 扫描加并发上限，避免同时启动过多 Python 子进程。
func limitCatalog(catalog session.Catalog, limit int) session.Catalog {
	if catalog == nil || limit <= 0 {
		return catalog
	}
	slots := make(chan struct{}, limit)
	return func(ctx context.Context, dir string) ([]session.Entry, error) {
		select {
		case slots <- struct{}{}:
		case <-ctx.Done():
			return nil, ctx.Err()
		}
		defer func() { <-slots }()
		return catalog(ctx, dir)
	}
}

// seedCommand 解析 seed 启动命令：内置运行时 > 环境变量 > 项目 venv 的 Python >
// PATH seed > uv 回退。
//
// 打包后的应用只用应用自带的运行时（或系统安装的 seed）：项目里的 runtime/、.venv/、
// pyproject.toml 都属于「被打开的工作区」，不该能替换客户端自己的代码。只有开发构建
// （mygo dev / go run）才允许走工作区源码，那时工作区就是 seed 仓库本身。
func seedCommand(workspace string) []string {
	if mygo.App.IsPackaged() {
		if resources, err := mygo.App.Path(mygo.PathResources); err == nil {
			if command := bundledSeedCommand(resources); command != nil {
				return command
			}
		} else {
			log.Printf("读取应用资源目录：%v", err)
		}
	}
	if value := strings.TrimSpace(os.Getenv("SEED_DESKTOP_SEED_COMMAND")); value != "" {
		return strings.Fields(value)
	}
	if mygo.IsDev() {
		if root := seedProjectRoot(workspace); root != "" {
			if python := runtimePython(root); python != "" {
				return []string{python, "-m", "coding_agent"}
			}
			if python := venvPython(root); python != "" {
				return []string{python, "-m", "coding_agent"}
			}
		}
	}
	if _, err := exec.LookPath("seed"); err == nil {
		return []string{"seed"}
	}
	if mygo.IsDev() {
		if _, err := exec.LookPath("uv"); err == nil {
			if root := seedProjectRoot(workspace); root != "" {
				return []string{"uv", "run", "--no-sync", "--project", root, "seed"}
			}
		}
	}
	return []string{"seed"}
}

// bundledSeedCommand 返回打包进应用的 Python 启动命令；运行时缺失时返回 nil。
func bundledSeedCommand(resources string) []string {
	dir := filepath.Join(resources, "seed-runtime", "python")
	python := filepath.Join(dir, "bin", "python3")
	if runtime.GOOS == "windows" {
		python = filepath.Join(dir, "python.exe")
	}
	if info, err := os.Stat(python); err != nil || info.IsDir() {
		log.Printf("内置 Python 运行时不存在：%s", python)
		return nil
	}
	return []string{python, "-m", "coding_agent"}
}

// seedEnv 返回 seed 子进程需要的环境变量：隔离用户 site-packages，禁止写入字节码，
// 统一 UTF-8，并关闭 seed 自己的版本检查。
//
// PYTHONSAFEPATH 不可省略：子进程工作目录是用户工作区，`python -m` 会把 cwd 放在
// sys.path 首位，工作区里任何同名顶层包（ai/、agent/、coding_agent/、ui/）都会顶替
// 应用内置的 seed 包，导致打开一个项目就换掉了运行时。
// PYTHONPATH 与 PYTHONHOME 同样必须清空：它们是进程继承来的，父进程带什么子进程就
// 信什么，同样能把工作区（甚至任意目录）的代码插到内置包前面。
func seedEnv() []string {
	return []string{
		"PYTHONSAFEPATH=1",
		"PYTHONPATH=",
		"PYTHONHOME=",
		"PYTHONNOUSERSITE=1",
		"PYTHONDONTWRITEBYTECODE=1",
		"PYTHONUTF8=1",
		"SEED_DESKTOP=1",
		"SEED_SKIP_VERSION_CHECK=1",
	}
}

// runtimePython 返回仓库 runtime/<os>-<arch>/python 下的内置解释器。
func runtimePython(root string) string {
	dir := filepath.Join(root, "runtime", runtime.GOOS+"-"+runtime.GOARCH, "python")
	candidates := []string{
		filepath.Join(dir, "bin", "python3"),
		filepath.Join(dir, "bin", "python"),
	}
	if runtime.GOOS == "windows" {
		candidates = []string{filepath.Join(dir, "python.exe")}
	}
	for _, candidate := range candidates {
		if info, err := os.Stat(candidate); err == nil && !info.IsDir() {
			return candidate
		}
	}
	return ""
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
