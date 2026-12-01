// Package mention 索引工作区文件，并解析输入框末尾的 @ 文件引用。
package mention

import (
	"os"
	"path/filepath"
	"sort"
	"strings"

	"seed-desktop/internal/workspace"
)

const (
	// MaxRows 是候补的最大条数；弹层只构建可见行，其余由滚动查看。
	MaxRows = 500
	// maxEntries 是索引条目上限，避免遍历主目录等工作区时开销过大。
	maxEntries = 20000
)

// Entry 是工作区内一个可引用的文件或目录；Path 相对工作区并用 / 分隔。
type Entry struct {
	Path string
	Dir  bool
}

// Load 遍历工作区建立索引；workspacePath 支持 ~ 前缀。
func Load(workspacePath string) ([]Entry, error) {
	root := workspace.ExpandHome(workspacePath)
	if root == "" {
		root = "."
	}
	entries := make([]Entry, 0, 256)
	err := filepath.WalkDir(root, func(path string, item os.DirEntry, walkErr error) error {
		if walkErr != nil {
			return nil
		}
		if path == root {
			return nil
		}
		if item.IsDir() && workspace.SkipDir(item.Name()) {
			return filepath.SkipDir
		}
		rel, err := filepath.Rel(root, path)
		if err != nil {
			return nil
		}
		entries = append(entries, Entry{Path: filepath.ToSlash(rel), Dir: item.IsDir()})
		if len(entries) >= maxEntries {
			return filepath.SkipAll
		}
		return nil
	})
	sortShallow(entries)
	return entries, err
}

// Token 返回文本末尾正在输入的 @ 引用：query 是 @ 后的片段，start 是 @ 的字节偏移。
// 带引号的 @\" 允许查询包含空格，直到闭合引号为止。
func Token(text string) (query string, start int, active bool) {
	lineStart := strings.LastIndexByte(text, '\n') + 1
	if index := strings.LastIndex(text[lineStart:], `@"`); index >= 0 {
		prefix := text[lineStart+index+2:]
		if !strings.Contains(prefix, `"`) {
			return prefix, lineStart + index, true
		}
	}
	start = strings.LastIndexAny(text, " \t\n") + 1
	token := text[start:]
	if !strings.HasPrefix(token, "@") {
		return "", 0, false
	}
	rest := token[1:]
	if strings.HasPrefix(rest, `"`) {
		return "", 0, false
	}
	if strings.ContainsAny(rest, " \t\n") {
		return "", 0, false
	}
	return rest, start, true
}

// Apply 用 entry 替换文本末尾的 @ 引用；文件后加空格，目录后加 / 继续补全。
func Apply(text string, entry Entry) string {
	_, start, active := Token(text)
	if !active {
		return text
	}
	path := entry.Path
	suffix := " "
	if entry.Dir {
		path += "/"
		suffix = ""
	}
	value := "@" + path
	if strings.ContainsAny(path, " \t") {
		value = `@"` + path + `"`
	}
	return text[:start] + value + suffix
}

// Match 返回与 query 匹配的候选，最多 limit 条；目录排在文件前。
// 空查询直接使用 entries 的顺序，调用方应传入 Load 返回的索引。
func Match(entries []Entry, query string, limit int) []Entry {
	if limit <= 0 {
		return nil
	}
	q := strings.ToLower(strings.TrimSpace(query))
	q = strings.ReplaceAll(q, "\\", "/")
	if q == "" {
		return capEntries(entries, limit)
	}
	if strings.Contains(q, "/") {
		return capEntries(matchPath(entries, q), limit)
	}
	return capEntries(matchName(entries, q), limit)
}

// matchPath 按路径前缀补全：只列当前层的条目，目录可以继续深入。
func matchPath(entries []Entry, query string) []Entry {
	dir, base := splitQuery(query)
	rows := make([]Entry, 0, 32)
	for _, entry := range entries {
		path := strings.ToLower(entry.Path)
		if !strings.HasPrefix(path, dir) {
			continue
		}
		rest := path[len(dir):]
		if strings.Contains(rest, "/") {
			continue
		}
		if base != "" && !strings.HasPrefix(rest, base) {
			continue
		}
		rows = append(rows, entry)
	}
	sortEntries(rows)
	return rows
}

// matchName 按名称或路径包含匹配，精确与前缀命中优先。
func matchName(entries []Entry, query string) []Entry {
	type scored struct {
		entry Entry
		name  string
		score int
	}
	matches := make([]scored, 0, 32)
	for _, entry := range entries {
		path := strings.ToLower(entry.Path)
		name := path
		if index := strings.LastIndexByte(path, '/'); index >= 0 {
			name = path[index+1:]
		}
		score := -1
		switch {
		case name == query:
			score = 0
		case strings.HasPrefix(name, query):
			score = 1
		case strings.Contains(name, query):
			score = 2
		case strings.Contains(path, query):
			score = 3
		}
		if score >= 0 {
			matches = append(matches, scored{entry: entry, name: name, score: score})
		}
	}
	sort.SliceStable(matches, func(i, j int) bool {
		left, right := matches[i], matches[j]
		if left.score != right.score {
			return left.score < right.score
		}
		if left.entry.Dir != right.entry.Dir {
			return left.entry.Dir
		}
		if left.name != right.name {
			return left.name < right.name
		}
		return left.entry.Path < right.entry.Path
	})
	rows := make([]Entry, len(matches))
	for i, match := range matches {
		rows[i] = match.entry
	}
	return rows
}

// splitQuery 把路径查询拆成目录前缀与小写名称前缀。
func splitQuery(query string) (dir, base string) {
	if strings.HasSuffix(query, "/") {
		return query, ""
	}
	index := strings.LastIndexByte(query, '/')
	if index < 0 {
		return "", query
	}
	return query[:index+1], query[index+1:]
}

// sortEntries 先目录后文件，同一类按路径忽略大小写排序。
func sortEntries(rows []Entry) {
	sort.SliceStable(rows, func(i, j int) bool {
		if rows[i].Dir != rows[j].Dir {
			return rows[i].Dir
		}
		return strings.ToLower(rows[i].Path) < strings.ToLower(rows[j].Path)
	})
}

// sortShallow 让层级浅的条目排在前面，同层先目录后文件，避免空查询
// 时所有目录挤在根文件之前。
func sortShallow(rows []Entry) {
	sort.SliceStable(rows, func(i, j int) bool {
		leftDepth := strings.Count(rows[i].Path, "/")
		rightDepth := strings.Count(rows[j].Path, "/")
		if leftDepth != rightDepth {
			return leftDepth < rightDepth
		}
		if rows[i].Dir != rows[j].Dir {
			return rows[i].Dir
		}
		return strings.ToLower(rows[i].Path) < strings.ToLower(rows[j].Path)
	})
}

// capEntries 截断到 limit 条。
func capEntries(rows []Entry, limit int) []Entry {
	if len(rows) > limit {
		return rows[:limit]
	}
	return rows
}
