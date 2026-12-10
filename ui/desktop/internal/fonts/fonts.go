// Package fonts 注册桌面端使用的等宽字体；界面字体使用系统默认。
package fonts

import (
	_ "embed"
	"fmt"

	myui "github.com/egoist/mygo/ui"
)

// UI 与 Mono 是供 Font 使用的字体族名。
const (
	UI   = "system-ui"
	Mono = "JetBrains Mono"
)

//go:embed JetBrainsMono-Regular.ttf
var jetBrainsMono []byte

// Register 注册字体族；须在创建窗口前调用。
func Register() error {
	if err := myui.RegisterFont(jetBrainsMono, Mono); err != nil {
		return fmt.Errorf("注册等宽字体：%w", err)
	}
	return nil
}
