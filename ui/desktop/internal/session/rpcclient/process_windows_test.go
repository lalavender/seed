//go:build windows

package rpcclient

import (
	"os/exec"
	"testing"
)

// TestPrepareProcessHidesConsole 验证 Windows 子进程拿到无窗口控制台，
// 桌面端启动 seed 时不再出现 Python 控制台黑框。
func TestPrepareProcessHidesConsole(t *testing.T) {
	cmd := exec.Command("cmd.exe", "/c", "exit")
	prepareProcess(cmd)
	if cmd.SysProcAttr == nil {
		t.Fatal("缺少 SysProcAttr")
	}
	if cmd.SysProcAttr.CreationFlags&createNoWindow == 0 {
		t.Fatalf("CreationFlags = %#x，缺少 CREATE_NO_WINDOW", cmd.SysProcAttr.CreationFlags)
	}
}
