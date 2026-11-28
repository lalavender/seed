// Package fonts 内嵌并注册界面与等宽字体。
package fonts

import (
	_ "embed"
	"fmt"

	myui "github.com/egoist/mygo/ui"
)

// UI 与 Mono 是注册后供 Font 使用的字体族名。
const (
	UI   = "LXGW WenKai Screen"
	Mono = "JetBrains Mono"
)

//go:embed LXGWWenKaiScreen.ttf
var wenKai []byte

//go:embed JetBrainsMono-Regular.ttf
var jetBrainsMono []byte

// Register 注册字体族；须在创建窗口前调用。
func Register() error {
	if err := myui.RegisterFont(wenKai, UI); err != nil {
		return fmt.Errorf("注册界面字体：%w", err)
	}
	if err := myui.RegisterFont(jetBrainsMono, Mono); err != nil {
		return fmt.Errorf("注册等宽字体：%w", err)
	}
	return nil
}
