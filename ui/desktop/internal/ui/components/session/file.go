package sessionui

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
)

// DeleteSessionFile 删除会话文件：优先用 trash CLI 移入回收站，失败后退回直接删除。
func DeleteSessionFile(path string) error {
	return removeSessionFile(path, exec.LookPath)
}

// removeSessionFile 便于测试替换 trash 查找；文件不存在视为已删除。
func removeSessionFile(path string, lookPath func(string) (string, error)) error {
	if path == "" {
		return nil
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
