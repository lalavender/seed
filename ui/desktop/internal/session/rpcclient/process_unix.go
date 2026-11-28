//go:build unix

package rpcclient

import (
	"os/exec"
	"syscall"
)

// prepareProcess 让子进程成为独立进程组组长，便于整组终止 uv 与 seed。
func prepareProcess(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
}

// killProcessTree 终止整个进程组，避免 uv 被杀后 python 子进程残留。
func killProcessTree(cmd *exec.Cmd) {
	if cmd.Process == nil {
		return
	}
	pid := cmd.Process.Pid
	_ = syscall.Kill(-pid, syscall.SIGKILL)
	_ = cmd.Process.Kill()
}
