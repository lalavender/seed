package sessionui

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"testing"
)

func noTrash(string) (string, error) {
	return "", errors.New("trash 不可用")
}

func TestRemoveSessionFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s.jsonl")
	if err := os.WriteFile(path, []byte("{}\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := removeSessionFile(path, noTrash); err != nil {
		t.Fatalf("删除失败：%v", err)
	}
	if _, err := os.Stat(path); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("会话文件仍存在")
	}
}

func TestRemoveSessionFileMissingIsOK(t *testing.T) {
	path := filepath.Join(t.TempDir(), "missing.jsonl")
	if err := removeSessionFile(path, noTrash); err != nil {
		t.Fatalf("缺失文件应视为已删除：%v", err)
	}
}

func TestRemoveSessionFileEmptyPath(t *testing.T) {
	if err := removeSessionFile("", noTrash); err != nil {
		t.Fatalf("空路径不应报错：%v", err)
	}
}

func TestRemoveSessionFileUsesTrash(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "s.jsonl")
	if err := os.WriteFile(path, []byte("{}\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	script := filepath.Join(dir, "fake-trash")
	if err := os.WriteFile(script, []byte("#!/bin/sh\nrm -f -- \"$2\"\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	lookPath := func(string) (string, error) { return script, nil }
	if err := removeSessionFile(path, lookPath); err != nil {
		t.Fatalf("trash 删除失败：%v", err)
	}
	if _, err := os.Stat(path); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("会话文件仍存在")
	}
}

// writeSession 写入一个会话文件；parent 非空时首行带有 parentSession 字段，
// kind 非空时再带 parentSessionKind（内部子会话为非空，fork 为空）。
func writeSession(t *testing.T, path, parent, kind string) {
	t.Helper()
	header := map[string]any{"type": "session", "version": 3}
	if parent != "" {
		header["parentSession"] = parent
	}
	if kind != "" {
		header["parentSessionKind"] = kind
	}
	line, err := json.Marshal(header)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, append(line, '\n'), 0o644); err != nil {
		t.Fatal(err)
	}
}

// TestRemoveSessionFileCascades 确认删除父会话时先递归删除内部子会话与孙会话，
// 不解释 kind 的具体取值，其余文件不受影响。
func TestRemoveSessionFileCascades(t *testing.T) {
	dir := t.TempDir()
	parent := filepath.Join(dir, "parent.jsonl")
	child := filepath.Join(dir, "child.jsonl")
	grandchild := filepath.Join(dir, "grandchild.jsonl")
	pluginChild := filepath.Join(dir, "plugin-child.jsonl")
	sibling := filepath.Join(dir, "sibling.jsonl")
	writeSession(t, child, parent, "subagent")
	writeSession(t, grandchild, child, "subagent")
	writeSession(t, pluginChild, parent, "plugin-x")
	writeSession(t, parent, "", "")
	writeSession(t, sibling, "", "")

	if err := removeSessionFile(parent, noTrash); err != nil {
		t.Fatalf("级联删除失败：%v", err)
	}
	for _, path := range []string{parent, child, grandchild, pluginChild} {
		if _, err := os.Stat(path); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("会话文件仍存在：%s", path)
		}
	}
	if _, err := os.Stat(sibling); err != nil {
		t.Fatalf("兄弟会话不应被删除：%v", err)
	}
}

// TestRemoveSessionFileKeepsFork 确认 fork 分支只带 parentSession、kind 为空，不随父会话删除。
func TestRemoveSessionFileKeepsFork(t *testing.T) {
	dir := t.TempDir()
	parent := filepath.Join(dir, "parent.jsonl")
	fork := filepath.Join(dir, "fork.jsonl")
	writeSession(t, parent, "", "")
	writeSession(t, fork, parent, "")

	if err := removeSessionFile(parent, noTrash); err != nil {
		t.Fatalf("删除父会话失败：%v", err)
	}
	if _, err := os.Stat(parent); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("父会话文件仍存在")
	}
	if _, err := os.Stat(fork); err != nil {
		t.Fatalf("fork 分支不应被删除：%v", err)
	}
}

// TestRemoveSessionFileCascadeUsesTrash 确认级联删除同样优先走 trash。
func TestRemoveSessionFileCascadeUsesTrash(t *testing.T) {
	dir := t.TempDir()
	parent := filepath.Join(dir, "parent.jsonl")
	child := filepath.Join(dir, "child.jsonl")
	writeSession(t, child, parent, "subagent")
	writeSession(t, parent, "", "")
	script := filepath.Join(dir, "fake-trash")
	if err := os.WriteFile(script, []byte("#!/bin/sh\nrm -f -- \"$2\"\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	lookPath := func(string) (string, error) { return script, nil }
	if err := removeSessionFile(parent, lookPath); err != nil {
		t.Fatalf("trash 级联删除失败：%v", err)
	}
	for _, path := range []string{parent, child} {
		if _, err := os.Stat(path); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("会话文件仍存在：%s", path)
		}
	}
}
