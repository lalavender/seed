package sidebar

const (
	// DefaultWidth 是侧栏默认宽度。
	DefaultWidth float32 = 252
	// MinWidth 是拖动下限。
	MinWidth float32 = 100
	// MaxWidth 是拖动上限。
	MaxWidth float32 = 420
)

// 收起后的窄条宽度；调整面板布局时也按此值预留空间。
const CollapsedWidth float32 = 52

// Host 是侧栏操作对应用外壳的依赖。
type Host interface {
	// Refresh 请求重绘窗口。
	Refresh()
	// SaveConfig 持久化桌面端设置。
	SaveConfig()
}

// Resize 按拖动增量调整侧栏宽度；收起时向右拖动展开，拖到最小宽度以下直接收起。
func Resize(st *State, delta float32, host Host) {
	if delta == 0 {
		return
	}
	if st.Collapsed {
		if delta > 0 {
			st.Collapsed = false
			if st.Width < MinWidth {
				st.Width = DefaultWidth
			}
			host.SaveConfig()
			host.Refresh()
		}
		return
	}
	width := st.Width + delta
	if width < MinWidth {
		st.Collapsed = true
		host.SaveConfig()
		host.Refresh()
		return
	}
	if width > MaxWidth {
		width = MaxWidth
	}
	st.Width = width
	host.Refresh()
}

// ToggleCollapsed 切换侧栏收起状态并持久化。
func ToggleCollapsed(st *State, host Host) {
	st.Collapsed = !st.Collapsed
	host.SaveConfig()
	host.Refresh()
}
