//go:build !unix && !windows

package rpcclient

import "os/exec"

// prepareProcess 在不支持进程组的平台上不做处理。
func prepareProcess(cmd *exec.Cmd) {}

// killProcessTree 终止子进程。
func killProcessTree(cmd *exec.Cmd) {
	if cmd.Process != nil {
		_ = cmd.Process.Kill()
	}
}
