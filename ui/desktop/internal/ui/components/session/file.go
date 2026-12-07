package sessionui

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

// maxSessionHeaderBytes 是会话文件首行的读取上限；首行只有会话头，正常远小于此。
const maxSessionHeaderBytes = 1 << 20

// DeleteSessionFile 删除会话文件及其全部内部子会话：优先用 trash CLI 移入回收站，
// 失败后退回直接删除。子会话与父会话同目录，通过首行的 parentSession 关联；
// 只有 parentSessionKind 非空（内部子会话）的才随父删除，fork 分支（空 kind）保留。
func DeleteSessionFile(path string) error {
	return removeSessionTree(path, exec.LookPath, map[string]bool{})
}

// removeSessionFile 便于测试替换 trash 查找；文件不存在视为已删除。
func removeSessionFile(path string, lookPath func(string) (string, error)) error {
	return removeSessionTree(path, lookPath, map[string]bool{})
}

// removeSessionTree 先递归删除内部子会话文件，再删除自身。
// visited 防止异常的父子环（手改过的 parentSession）导致无限递归。
func removeSessionTree(path string, lookPath func(string) (string, error), visited map[string]bool) error {
	if path == "" {
		return nil
	}
	key := filepath.Clean(path)
	if visited[key] {
		return nil
	}
	visited[key] = true
	for _, child := range childSessionFiles(path) {
		if err := removeSessionTree(child, lookPath, visited); err != nil {
			return err
		}
	}
	if trash, err := lookPath("trash"); err == nil {
		if err := exec.Command(trash, "--", path).Run(); err == nil {
			return nil
		}
	}
	if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("删除会话文件：%w", err)
	}
	return nil
}

// sessionHeader 是会话 JSONL 首行里桌面端关心的字段。
type sessionHeader struct {
	ParentSession     string `json:"parentSession"`
	ParentSessionKind string `json:"parentSessionKind"`
}

// childSessionFiles 扫描同目录的 JSONL，返回首行指向 path 的内部子会话文件。
func childSessionFiles(path string) []string {
	dir := filepath.Dir(path)
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil
	}
	var children []string
	for _, entry := range entries {
		if entry.IsDir() || !strings.HasSuffix(entry.Name(), ".jsonl") {
			continue
		}
		candidate := filepath.Join(dir, entry.Name())
		if samePath(candidate, path) {
			continue
		}
		header := sessionHeaderOf(candidate)
		if header.ParentSessionKind == "" {
			continue
		}
		if samePath(header.ParentSession, path) {
			children = append(children, candidate)
		}
	}
	return children
}

// sessionHeaderOf 读取会话 JSONL 首行的会话头；读不到时返回零值。
func sessionHeaderOf(path string) sessionHeader {
	file, err := os.Open(path)
	if err != nil {
		return sessionHeader{}
	}
	defer func() { _ = file.Close() }()
	scanner := bufio.NewScanner(file)
	scanner.Buffer(make([]byte, 0, 64<<10), maxSessionHeaderBytes)
	if !scanner.Scan() {
		return sessionHeader{}
	}
	var header sessionHeader
	if json.Unmarshal(scanner.Bytes(), &header) != nil {
		return sessionHeader{}
	}
	return header
}

// samePath 比较两个会话文件路径；清空路径永不相等，两者都存在时再按文件身份比较，
// 兼容 /var 与 /private/var 这类符号链接差异。
func samePath(a, b string) bool {
	if a == "" || b == "" {
		return false
	}
	if filepath.Clean(a) == filepath.Clean(b) {
		return true
	}
	infoA, errA := os.Stat(a)
	infoB, errB := os.Stat(b)
	return errA == nil && errB == nil && os.SameFile(infoA, infoB)
}
