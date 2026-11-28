package sidebar

import (
	"github.com/egoist/mygo"
	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/ui/components"
)

// themeButton 在侧栏左下角提供系统/浅色/深色切换。
func themeButton(c *myui.Context, m components.Model) {
	icon := components.IconThemeAuto
	switch m.Theme {
	case mygo.ThemeLight:
		icon = components.IconSun
	case mygo.ThemeDark:
		icon = components.IconMoon
	}
	btn := myui.ButtonBase(c).Size(28, 28).Radius(7).Center().
		Label("主题").Tooltip("主题")
	if btn.Hovered() {
		btn.Background(m.Palette.SurfaceHover())
	}
	btn.Children(func() {
		myui.Icon(c, icon).FontSize(13).TextColor(m.Palette.Muted())
	})
	btn.Menu(func(menu *myui.Menu) {
		if menu.Item("跟随系统").Radio(m.Theme == mygo.ThemeSystem).Chosen() {
			m.Actions.SetTheme(mygo.ThemeSystem)
		}
		if menu.Item("浅色").Radio(m.Theme == mygo.ThemeLight).Chosen() {
			m.Actions.SetTheme(mygo.ThemeLight)
		}
		if menu.Item("深色").Radio(m.Theme == mygo.ThemeDark).Chosen() {
			m.Actions.SetTheme(mygo.ThemeDark)
		}
	})
}
