package workspace

import (
	"os"
	"path/filepath"
	"testing"
)

func TestExpandHome(t *testing.T) {
	home, err := os.UserHomeDir()
	if err != nil {
		t.Skip("没有用户主目录")
	}
	if got := ExpandHome("~"); got != home {
		t.Fatalf("~ = %q，期望 %q", got, home)
	}
	if got := ExpandHome("~/docs"); got != filepath.Join(home, "docs") {
		t.Fatalf("~/docs = %q", got)
	}
	if got := ExpandHome("/tmp/x"); got != "/tmp/x" {
		t.Fatalf("绝对路径不应改写：%q", got)
	}
}

func TestSkipDir(t *testing.T) {
	if !SkipDir("node_modules") || !SkipDir(".git") {
		t.Fatal("依赖与缓存目录应被跳过")
	}
	if SkipDir("src") {
		t.Fatal("普通目录不应被跳过")
	}
}
