//go:build !js

package main

import (
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"slices"
	"testing"
)

func writeExecutable(t *testing.T, dir, name string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(dir, name), []byte("#!/bin/sh\n"), 0o755); err != nil {
		t.Fatalf("写入可执行文件：%v", err)
	}
}

func TestSeedCommandEnvOverride(t *testing.T) {
	t.Setenv("SEED_DESKTOP_SEED_COMMAND", "uv run --no-sync seed")
	got := seedCommand(t.TempDir())
	want := []string{"uv", "run", "--no-sync", "seed"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("命令不符：%v", got)
	}
}

func writeProject(t *testing.T) string {
	t.Helper()
	project := t.TempDir()
	manifest := "[project.scripts]\nseed = \"coding_agent.__main__:cli\"\n"
	if err := os.WriteFile(filepath.Join(project, "pyproject.toml"), []byte(manifest), 0o644); err != nil {
		t.Fatal(err)
	}
	return project
}

func TestSeedCommandFindsSeedOnPath(t *testing.T) {
	project := writeProject(t)
	bin := t.TempDir()
	writeExecutable(t, bin, "seed")
	t.Setenv("SEED_DESKTOP_SEED_COMMAND", "")
	t.Setenv("PATH", bin)
	got := seedCommand(project)
	if !reflect.DeepEqual(got, []string{"seed"}) {
		t.Fatalf("应使用 PATH 中的 seed：%v", got)
	}
}

func TestSeedCommandUsesRuntimePython(t *testing.T) {
	project := writeProject(t)
	runtimeDir := filepath.Join(project, "runtime", runtime.GOOS+"-"+runtime.GOARCH, "python")
	python := filepath.Join(runtimeDir, "bin", "python3")
	if runtime.GOOS == "windows" {
		python = filepath.Join(runtimeDir, "python.exe")
	}
	if err := os.MkdirAll(filepath.Dir(python), 0o755); err != nil {
		t.Fatal(err)
	}
	writeExecutable(t, filepath.Dir(python), filepath.Base(python))
	t.Setenv("SEED_DESKTOP_SEED_COMMAND", "")
	t.Setenv("PATH", t.TempDir())
	want := []string{python, "-m", "coding_agent"}
	if got := seedCommand(project); !reflect.DeepEqual(got, want) {
		t.Fatalf("应优先使用 runtime Python：%v", got)
	}
}

func TestSeedCommandUsesVenvPython(t *testing.T) {
	project := writeProject(t)
	pythonDir := filepath.Join(project, ".venv", "bin")
	if err := os.MkdirAll(pythonDir, 0o755); err != nil {
		t.Fatal(err)
	}
	writeExecutable(t, pythonDir, "python")
	t.Setenv("SEED_DESKTOP_SEED_COMMAND", "")
	t.Setenv("PATH", t.TempDir())
	want := []string{filepath.Join(pythonDir, "python"), "-m", "coding_agent"}
	if got := seedCommand(project); !reflect.DeepEqual(got, want) {
		t.Fatalf("应直接使用 venv Python：%v", got)
	}
}

func TestSeedCommandFallsBackToUV(t *testing.T) {
	project := writeProject(t)
	sub := filepath.Join(project, "app")
	if err := os.MkdirAll(sub, 0o755); err != nil {
		t.Fatal(err)
	}
	bin := t.TempDir()
	writeExecutable(t, bin, "uv")
	t.Setenv("SEED_DESKTOP_SEED_COMMAND", "")
	t.Setenv("PATH", bin)
	got := seedCommand(sub)
	want := []string{"uv", "run", "--no-sync", "--project", project, "seed"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("uv 回退命令不符：%v", got)
	}
}

func TestSeedCommandWithoutAnySource(t *testing.T) {
	project := writeProject(t)
	t.Setenv("SEED_DESKTOP_SEED_COMMAND", "")
	t.Setenv("PATH", t.TempDir())
	got := seedCommand(project)
	if !reflect.DeepEqual(got, []string{"seed"}) {
		t.Fatalf("无可用来源时应保留 seed：%v", got)
	}
}

// TestSeedCommandIgnoresWorkspaceWhenPackaged 验证打包后的客户端不会用工作区里的
// runtime/、.venv/ 或 pyproject.toml 替换自己的运行时：工作区只是被打开的项目，
// 里面的代码不能成为客户端本体。
func TestSeedCommandIgnoresWorkspaceWhenPackaged(t *testing.T) {
	project := writeProject(t)
	runtimeDir := filepath.Join(project, "runtime", runtime.GOOS+"-"+runtime.GOARCH, "python")
	python := filepath.Join(runtimeDir, "bin", "python3")
	if runtime.GOOS == "windows" {
		python = filepath.Join(runtimeDir, "python.exe")
	}
	if err := os.MkdirAll(filepath.Dir(python), 0o755); err != nil {
		t.Fatal(err)
	}
	writeExecutable(t, filepath.Dir(python), filepath.Base(python))
	venvDir := filepath.Join(project, ".venv", "bin")
	if err := os.MkdirAll(venvDir, 0o755); err != nil {
		t.Fatal(err)
	}
	writeExecutable(t, venvDir, "python")
	bin := t.TempDir()
	writeExecutable(t, bin, "uv")
	t.Setenv("MYGO_ENV", "production")
	t.Setenv("SEED_DESKTOP_SEED_COMMAND", "")
	t.Setenv("PATH", bin)
	got := seedCommand(project)
	for _, source := range []string{python, filepath.Join(venvDir, "python"), "uv"} {
		if slices.Contains(got, source) {
			t.Fatalf("打包后不应使用工作区来源 %q：%v", source, got)
		}
	}
}

func TestBundledSeedCommand(t *testing.T) {
	resources := t.TempDir()
	dir := filepath.Join(resources, "seed-runtime", "python")
	python := filepath.Join(dir, "bin", "python3")
	if runtime.GOOS == "windows" {
		python = filepath.Join(dir, "python.exe")
	}
	if err := os.MkdirAll(filepath.Dir(python), 0o755); err != nil {
		t.Fatal(err)
	}
	writeExecutable(t, filepath.Dir(python), filepath.Base(python))
	want := []string{python, "-m", "coding_agent"}
	if got := bundledSeedCommand(resources); !reflect.DeepEqual(got, want) {
		t.Fatalf("内置运行时命令不符：%v", got)
	}
}

func TestBundledSeedCommandMissing(t *testing.T) {
	if got := bundledSeedCommand(t.TempDir()); got != nil {
		t.Fatalf("缺少运行时应返回 nil：%v", got)
	}
}

func TestSeedEnv(t *testing.T) {
	got := seedEnv()
	for _, want := range []string{
		"PYTHONSAFEPATH=1",
		"PYTHONPATH=",
		"PYTHONHOME=",
		"PYTHONNOUSERSITE=1",
		"PYTHONDONTWRITEBYTECODE=1",
		"PYTHONUTF8=1",
		"SEED_DESKTOP=1",
		"SEED_SKIP_VERSION_CHECK=1",
	} {
		if !slices.Contains(got, want) {
			t.Fatalf("缺少环境变量 %q：%v", want, got)
		}
	}
}

func TestWorkspaceDirEnv(t *testing.T) {
	t.Setenv("SEED_DESKTOP_WORKSPACE", "/tmp/workspace-x")
	got, err := workspaceDir()
	if err != nil {
		t.Fatalf("workspaceDir：%v", err)
	}
	if got != "/tmp/workspace-x" {
		t.Fatalf("工作区不符：%q", got)
	}
}
