package sidebar

import (
	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

// RenameDialog 是项目/会话重命名的模态浮层。
func RenameDialog(c *myui.Context, m components.Model) {
	if m.Rename == nil {
		return
	}
	p := m.Palette
	scrim := myui.Column(c).Absolute().Top(0).Right(0).Bottom(0).Left(0).
		Background(myui.RGBA(0, 0, 0, 0.35)).Center()
	scrim.Children(func() {
		card := myui.Column(c).Width(360).Padding(16).Gap(12).
			Background(p.Surface()).Radius(12).Border(1, p.Border()).
			Shadow(0, 8, 24, 0, p.Shadow())
		card.Children(func() {
			myui.Text(c, m.Rename.Title).FontSize(14).FontWeight(600)
			in := myui.TextInput(c, m.Rename.Draft).AutoFocus().
				Label("名称").Placeholder("输入名称")
			if in.Submitted() {
				m.Actions.ConfirmRename()
			}
			in.OnTextKey(func(k myui.TextKey) bool {
				if k.Key == myui.KeyEscape {
					m.Actions.CancelRename()
					return true
				}
				return false
			})
			myui.Row(c).Gap(8).Justify(myui.End).Children(func() {
				if myui.Button(c, "取消").Clicked() {
					m.Actions.CancelRename()
				}
				if myui.PrimaryButton(c, "保存").Clicked() {
					m.Actions.ConfirmRename()
				}
			})
		})
	})
}
