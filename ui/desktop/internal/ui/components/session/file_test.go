package sessionui

import (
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
