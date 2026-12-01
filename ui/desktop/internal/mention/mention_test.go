// Package mention 的索引、查询解析与匹配测试。
package mention

import (
	"os"
	"path/filepath"
	"testing"
)

func TestToken(t *testing.T) {
	cases := []struct {
		text   string
		query  string
		start  int
		active bool
	}{
		{"", "", 0, false},
		{"普通文本", "", 0, false},
		{"@", "", 0, true},
		{"看 @src/co", "src/co", 4, true},
		{"看\n@src", "src", 4, true},
		{"邮箱 a@b.com", "", 0, false},
		{"@src 后文", "", 0, false},
		{`@"我的 文件`, "我的 文件", 0, true},
		{`看 @"我的 文件`, "我的 文件", 4, true},
		{`@"已闭合"`, "", 0, false},
	}
	for _, tc := range cases {
		query, start, active := Token(tc.text)
		if query != tc.query || start != tc.start || active != tc.active {
			t.Fatalf("Token(%q) = (%q, %d, %v)，期望 (%q, %d, %v)",
				tc.text, query, start, active, tc.query, tc.start, tc.active)
		}
	}
}

func TestApply(t *testing.T) {
	cases := []struct {
		text  string
		entry Entry
		want  string
	}{
		{"看 @co", Entry{Path: "ui/composer.go"}, "看 @ui/composer.go "},
		{"@ui", Entry{Path: "ui", Dir: true}, "@ui/"},
		{"@src", Entry{Path: "src/my dir", Dir: true}, `@"src/my dir/"`},
		{"无引用", Entry{Path: "a.go"}, "无引用"},
	}
	for _, tc := range cases {
		if got := Apply(tc.text, tc.entry); got != tc.want {
			t.Fatalf("Apply(%q, %+v) = %q，期望 %q", tc.text, tc.entry, got, tc.want)
		}
	}
}

func TestMatchEmptyQueryListsWorkspace(t *testing.T) {
	entries := []Entry{
		{Path: "ui/composer.go"},
		{Path: "README.md"},
		{Path: "ui", Dir: true},
		{Path: "docs", Dir: true},
	}
	// Load 返回的索引已按层级排好；空查询直接复用它，避免每帧复制排序。
	sortShallow(entries)
	rows := Match(entries, "", MaxRows)
	if len(rows) != 4 {
		t.Fatalf("空查询应列出全部索引条目：%+v", rows)
	}
	if !rows[0].Dir || !rows[1].Dir || rows[2].Path != "README.md" {
		t.Fatalf("同层目录应先于文件，根文件应先于深层文件：%+v", rows)
	}
	if rows[3].Path != "ui/composer.go" {
		t.Fatalf("深层文件应排在后面：%+v", rows)
	}
}

func TestMatchNameRanksAndCaps(t *testing.T) {
	entries := []Entry{
		{Path: "src/commit.go"},
		{Path: "src/composer.go"},
		{Path: "docs/compose.md"},
		{Path: "compose", Dir: true},
	}
	rows := Match(entries, "compo", 2)
	if len(rows) != 2 {
		t.Fatalf("应截断到限制条数：%+v", rows)
	}
	if rows[0].Path != "compose" {
		t.Fatalf("名称精确前缀应优先：%+v", rows)
	}
}

func TestMatchPathListsOneLevel(t *testing.T) {
	entries := []Entry{
		{Path: "ui/composer.go"},
		{Path: "ui/components", Dir: true},
		{Path: "ui/components/chat", Dir: true},
		{Path: "ui/components/chat/composer.go"},
		{Path: "other/composer.go"},
	}
	rows := Match(entries, "ui/co", MaxRows)
	if len(rows) != 2 {
		t.Fatalf("路径查询只应列出当前层：%+v", rows)
	}
	if rows[0].Path != "ui/components" || rows[1].Path != "ui/composer.go" {
		t.Fatalf("目录应先于文件并按名称排序：%+v", rows)
	}
	rows = Match(entries, "ui/components/", MaxRows)
	if len(rows) != 1 || rows[0].Path != "ui/components/chat" {
		t.Fatalf("目录查询应列出其子项：%+v", rows)
	}
}

func TestLoadSkipsDependencyDirs(t *testing.T) {
	root := t.TempDir()
	files := []string{
		"README.md",
		"ui/composer.go",
		"node_modules/pkg/index.js",
		".git/HEAD",
	}
	for _, name := range files {
		path := filepath.Join(root, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte("x"), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	entries, err := Load(root)
	if err != nil {
		t.Fatal(err)
	}
	paths := map[string]bool{}
	for _, entry := range entries {
		paths[entry.Path] = true
	}
	if !paths["README.md"] || !paths["ui/composer.go"] {
		t.Fatalf("普通文件应被索引：%+v", entries)
	}
	if paths["node_modules/pkg/index.js"] || paths["node_modules"] || paths[".git"] {
		t.Fatalf("依赖目录应被跳过：%+v", entries)
	}
}
