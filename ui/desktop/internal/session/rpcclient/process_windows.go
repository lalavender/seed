//go:build windows

package rpcclient

import (
	"os/exec"
	"syscall"
)

// createNoWindow 是 CreateProcess 的 CREATE_NO_WINDOW 标志。
const createNoWindow = 0x08000000

// prepareProcess 让子进程在没有窗口的控制台中运行。
//
// 桌面端按 GUI 子系统链接，自身没有控制台。此时直接启动 python.exe 这类控制台程序，
// 系统会为它新建一个控制台窗口，界面上看到的就是一个黑色命令行窗口。
// CREATE_NO_WINDOW 让子进程的控制台没有窗口；子进程再启动的控制台程序共用同一个控制台，
// 因此 seed 执行的命令也不会各自弹出窗口。
func prepareProcess(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: createNoWindow}
}

// killProcessTree 终止子进程。
func killProcessTree(cmd *exec.Cmd) {
	if cmd.Process != nil {
		_ = cmd.Process.Kill()
	}
}
