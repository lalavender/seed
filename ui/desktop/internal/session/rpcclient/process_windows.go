//go:build windows

package rpcclient

import "os/exec"

// prepareProcess 在 Windows 上不创建进程组。
func prepareProcess(cmd *exec.Cmd) {}

// killProcessTree 终止子进程。
func killProcessTree(cmd *exec.Cmd) {
	if cmd.Process != nil {
		_ = cmd.Process.Kill()
	}
}
