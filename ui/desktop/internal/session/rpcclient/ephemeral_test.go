package rpcclient

import (
	"reflect"
	"testing"

	"seed-desktop/internal/session"
)

// 预览启动必须映射为 --no-session，避免新建会话页面留下空会话文件。
func TestBuildArgsEphemeral(t *testing.T) {
	got := buildArgs(Options{
		Command: []string{"seed"},
		Launch:  session.Launch{Ephemeral: true},
	})
	want := []string{"--no-session", "--mode", "rpc"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("预览启动参数不符：%v", got)
	}
}
