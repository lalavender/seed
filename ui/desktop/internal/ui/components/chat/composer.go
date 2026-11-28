package chat

import (
	"strconv"
	"strings"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/session"
)

// thinkingLevels 是思考强度档位，与 seed 的 ModelThinkingLevel 一致。
var thinkingLevels = []string{"off", "minimal", "low", "medium", "high", "xhigh", "max"}

// Composer 渲染输入卡片、工具条、发送/停止与下方上下文行。
func Composer(c *myui.Context, m components.Model) {
	p := m.Palette
	myui.Column(c).Padding(10, 24, 8, 24).Gap(8).Children(func() {
		if _, active := slashQuery(m); active {
			if len(m.Current.Commands) == 0 {
				m.Actions.EnsureCommands()
			}
			if matches := slashMatches(m); len(matches) > 0 {
				slashPalette(c, m, matches)
			}
		}
		card := components.ContentColumn(c).Background(p.Surface()).Radius(12).
			Border(1, p.Border())
		card.Children(func() {
			in := myui.TextAreaBase(c, m.Current.Draft).Placeholder("给 seed 发消息…").
				Lines(2, 8).Padding(12, 12, 0, 12).AutoFocus().
				PlaceholderColor(p.Muted()).CaretColor(p.AccentInk()).
				SelectionColor(p.Selection())
			in.OnTextKey(func(k myui.TextKey) bool {
				if k.Mods == myui.Cmd {
					switch k.Key {
					case myui.KeyUp:
						m.Actions.PreviousTurn()
						return true
					case myui.KeyDown:
						m.Actions.NextTurn()
						return true
					case myui.KeyHome:
						m.Actions.JumpTop()
						return true
					case myui.KeyEnd:
						m.Actions.JumpLatest()
						return true
					}
				}
				if k.Key == myui.KeyEnter && k.Mods == 0 {
					m.Actions.Send(k.Text())
					k.SetText("")
					return true
				}
				return false
			})
			myui.Row(c).Padding(6, 8, 8, 8).Gap(6).AlignItems(myui.Center).Children(func() {
				plusButton(c, m)
				attachButton(c, m)
				approvalButton(c, m)
				myui.Spacer(c)
				if !m.Current.Compact {
					thinkingControl(c, m)
				}
				modelButton(c, m)
				if !m.Current.Compact {
					micButton(c, m)
				}
				sendButton(c, m)
			})
		})
		metaRow(c, m)
	})
}

// slashQuery 返回斜杠输入的前缀查询；非斜杠或已输入参数时 active 为 false。
func slashQuery(m components.Model) (string, bool) {
	draft := m.Current.Draft
	if draft == nil {
		return "", false
	}
	text := *draft
	if !strings.HasPrefix(text, "/") || strings.ContainsAny(text, " \n") {
		return "", false
	}
	return strings.ToLower(strings.TrimPrefix(text, "/")), true
}

// slashMatches 返回与输入开头斜杠片段匹配的命令。
func slashMatches(m components.Model) []session.Command {
	query, active := slashQuery(m)
	if !active {
		return nil
	}
	matches := make([]session.Command, 0, len(m.Current.Commands))
	for _, command := range m.Current.Commands {
		if strings.HasPrefix(strings.ToLower(command.Name), query) {
			matches = append(matches, command)
		}
	}
	if len(matches) > 8 {
		matches = matches[:8]
	}
	return matches
}

// slashPalette 是输入区上方的斜杠命令候选，点击插入命令。
func slashPalette(c *myui.Context, m components.Model, commands []session.Command) {
	p := m.Palette
	panel := components.ContentColumn(c).Background(p.Surface()).Radius(8).
		Border(1, p.Border()).Padding(4).Clip()
	panel.Children(func() {
		myui.Column(c).Gap(2).Children(func() {
			for _, command := range commands {
				row := myui.ButtonBase(c).FillWidth().Padding(5, 8).Radius(6).
					Label(command.Name)
				if row.Hovered() {
					row.Background(p.SurfaceHover())
				}
				row.Children(func() {
					myui.Row(c).FillWidth().Gap(10).AlignItems(myui.Center).Children(func() {
						components.Mono(c, "/"+command.Name, 11.5, p.Text()).Width(170)
						myui.Text(c, command.Description).FontSize(11.5).
							TextColor(p.Muted()).Grow(1).SingleLine()
						if command.Source != "" {
							components.Micro(c, command.Source, p.Muted())
						}
					})
				})
				row.OnClick(func() {
					m.Actions.InsertCommand(command.Name)
				})
			}
		})
	})
}

func plusButton(c *myui.Context, m components.Model) {
	p := m.Palette
	btn := myui.ButtonBase(c).Size(28, 28).Radius(999).Center().
		Label("更多").Tooltip("更多").Border(1, p.Border())
	if btn.Hovered() {
		btn.Background(p.SurfaceHover())
	}
	btn.Children(func() {
		myui.Icon(c, components.IconPlus).FontSize(13).TextColor(p.Muted())
	})
	btn.Menu(func(menu *myui.Menu) {
		if menu.Item("新建会话").Chosen() {
			m.Actions.NewSession()
		}
		if menu.Item("清空输入").Chosen() {
			*m.Current.Draft = ""
		}
		if menu.Item("添加文件…").Chosen() {
			m.Actions.AttachFiles()
		}
	})
}

func attachButton(c *myui.Context, m components.Model) {
	btn := components.IconButton(c, m.Palette, components.IconPaperclip, "添加文件", 28)
	btn.OnClick(m.Actions.AttachFiles)
}

func approvalButton(c *myui.Context, m components.Model) {
	p := m.Palette
	label := "自动审批"
	if m.Current.Approval == "manual" {
		label = "每步确认"
	}
	btn := myui.ButtonBase(c).Padding(3, 8).Radius(6).Center().
		Label(label).Tooltip("审批策略")
	if m.Current.Compact {
		btn.Padding(3, 5)
	}
	if btn.Hovered() {
		btn.Background(p.SurfaceHover())
	}
	btn.Children(func() {
		myui.Icon(c, components.IconApproval).FontSize(12).TextColor(p.Muted())
		if !m.Current.Compact {
			myui.Text(c, label).FontSize(11).TextColor(p.Muted())
		}
		myui.Icon(c, components.IconChevronDown).FontSize(10).TextColor(p.Muted())
	})
	btn.Menu(func(menu *myui.Menu) {
		if menu.Item("自动审批").Radio(m.Current.Approval != "manual").Chosen() {
			m.Actions.SetApproval("auto")
		}
		if menu.Item("每步确认").Radio(m.Current.Approval == "manual").Chosen() {
			m.Actions.SetApproval("manual")
		}
	})
}

func modelButton(c *myui.Context, m components.Model) {
	p := m.Palette
	label := m.ModelLabels[m.Current.ModelIndex]
	btn := myui.ButtonBase(c).Padding(3, 8).Radius(6).Center().
		Label(label).Tooltip("模型")
	if btn.Hovered() {
		btn.Background(p.SurfaceHover())
	}
	btn.Children(func() {
		myui.Icon(c, components.IconModel).FontSize(13).TextColor(p.AccentInk())
		myui.Text(c, label).FontSize(11.5).TextColor(p.Text())
		myui.Icon(c, components.IconChevronDown).FontSize(10).TextColor(p.Muted())
	})
	btn.Menu(func(menu *myui.Menu) {
		for i, option := range m.ModelLabels {
			item := menu.Item(option)
			item.ID(strconv.Itoa(i))
			if item.Checked(i == m.Current.ModelIndex).Chosen() {
				m.Actions.SetModel(i)
			}
		}
	})
}

// thinkingControl 用离散滑杆选择思考强度，右侧显示当前档位。
func thinkingControl(c *myui.Context, m components.Model) {
	p := m.Palette
	index := 0
	for i, level := range thinkingLevels {
		if level == m.Current.ThinkingLevel {
			index = i
			break
		}
	}
	value := float64(index)
	group := myui.Row(c).Gap(6).AlignItems(myui.Center).Tooltip("思考强度")
	group.Children(func() {
		components.Micro(c, strings.ToUpper(thinkingLevels[index]), p.Muted())
		slider := myui.SliderBase(c, &value, 0, float64(len(thinkingLevels)-1)).
			Step(1).Width(72).Height(18)
		slider.Draw(func(painter *myui.Painter, r myui.Rect) {
			cy := r.Y + r.H/2
			span := float32(len(thinkingLevels) - 1)
			frac := float32(value) / span
			painter.Fill(myui.Rect{X: r.X, Y: cy - 1, W: r.W, H: 2}, p.Border(), 1)
			painter.Fill(myui.Rect{X: r.X, Y: cy - 1, W: r.W * frac, H: 2}, p.Accent(), 1)
			for i := 0; i <= int(span); i++ {
				x := r.X + r.W*float32(i)/span
				painter.Fill(myui.Rect{X: x - 1, Y: cy - 1, W: 2, H: 2}, p.Muted(), 1)
			}
			painter.Fill(myui.Rect{X: r.X + r.W*frac - 4, Y: cy - 4, W: 8, H: 8}, p.Accent(), 4)
		})
		if slider.Changed() {
			next := int(value + 0.5)
			if next < 0 {
				next = 0
			}
			if next >= len(thinkingLevels) {
				next = len(thinkingLevels) - 1
			}
			m.Actions.SetThinking(thinkingLevels[next])
		}
	})
}

func micButton(c *myui.Context, m components.Model) {
	btn := myui.ButtonBase(c).Size(28, 28).Radius(7).Center().
		Label("语音输入").Tooltip("语音输入未接入").Disabled(true)
	btn.Children(func() {
		myui.Icon(c, components.IconMic).FontSize(14).TextColor(m.Palette.Muted())
	})
}

// metaRow 与输入卡片同宽对齐，显示工作区、分支与上下文状态。
func metaRow(c *myui.Context, m components.Model) {
	p := m.Palette
	meta := components.ContentColumn(c)
	meta.Children(func() {
		myui.Row(c).FillWidth().Gap(16).AlignItems(myui.Center).Children(func() {
			if !m.Current.Compact {
				myui.Row(c).Gap(5).AlignItems(myui.Center).Children(func() {
					myui.Icon(c, components.IconMonitor).FontSize(11).TextColor(p.Muted())
					components.Micro(c, "本地", p.Muted())
				})
				myui.Row(c).Gap(5).AlignItems(myui.Center).Children(func() {
					myui.Icon(c, components.IconFolder).FontSize(11).TextColor(p.AccentInk())
					components.Mono(c, components.WorkspaceLabel(m.Current.Workspace), 10, p.Muted())
				})
				myui.Row(c).Gap(5).AlignItems(myui.Center).Children(func() {
					myui.Icon(c, components.IconBranch).FontSize(11).TextColor(p.Muted())
					components.Mono(c, "main", 10, p.Muted())
				})
			}
			myui.Spacer(c)
			dot := p.Success()
			if m.Current.Busy {
				dot = p.Accent()
			}
			myui.Box(c).Size(5, 5).Radius(999).Background(dot)
			components.Micro(c, m.Current.Status, p.Muted())
			if m.Current.Usage.Window > 0 {
				contextMeter(c, m.Current.Usage, p)
			}
		})
	})
}

// contextMeter 渲染上下文用量进度与百分比；压缩后用量未知时显示「?」。
func contextMeter(c *myui.Context, usage session.ContextUsage, p components.Palette) {
	frac := float64(0)
	label := "?"
	tooltip := "? / " + formatTokens(usage.Window)
	color := p.Accent()
	if usage.Percent != nil {
		frac = min(max(*usage.Percent/100, 0), 1)
		label = strconv.FormatFloat(*usage.Percent, 'f', 0, 64) + "%"
		switch {
		case *usage.Percent > 90:
			color = p.Danger()
		case *usage.Percent > 70:
			color = p.Warning()
		}
	}
	if usage.Tokens != nil {
		tooltip = formatTokens(*usage.Tokens) + " / " + formatTokens(usage.Window)
	}
	myui.Progress(c, frac).Width(56).Height(3).Radius(999).
		TextColor(color).Tooltip(tooltip)
	components.Mono(c, label, 9, p.Muted())
}

// formatTokens 缩写 token 数：1234 → 1.2k，148000 → 148k，1500000 → 1.5M。
func formatTokens(count int) string {
	switch {
	case count < 1000:
		return strconv.Itoa(count)
	case count < 10000:
		return strconv.FormatFloat(float64(count)/1000, 'f', 1, 64) + "k"
	case count < 1000000:
		return strconv.Itoa((count+500)/1000) + "k"
	case count < 10000000:
		return strconv.FormatFloat(float64(count)/1000000, 'f', 1, 64) + "M"
	default:
		return strconv.Itoa((count+500000)/1000000) + "M"
	}
}

// sendButton 在空白/可发送/生成中三种状态间切换。
func sendButton(c *myui.Context, m components.Model) {
	if m.Current.Busy {
		btn := myui.ButtonBase(c).Size(32, 32).Radius(999).Center().
			Label("停止").Tooltip("停止").
			Background(m.Palette.Danger().Alpha(0.12)).
			Border(1, m.Palette.Danger().Alpha(0.30)).
			Disabled(m.Current.Stopping)
		if btn.Hovered() {
			btn.Background(m.Palette.Danger().Alpha(0.18))
		}
		btn.Children(func() {
			myui.Icon(c, components.IconStop).FontSize(11).TextColor(m.Palette.Danger())
		})
		if btn.Clicked() {
			m.Actions.Stop()
		}
		return
	}
	empty := strings.TrimSpace(*m.Current.Draft) == ""
	if empty {
		btn := myui.ButtonBase(c).Size(32, 32).Radius(999).Center().
			Label("发送").Tooltip("发送").Disabled(true).
			Background(m.Palette.SurfaceHover()).Border(1, m.Palette.Border())
		btn.Children(func() {
			myui.Icon(c, components.IconSend).FontSize(14).TextColor(m.Palette.Muted())
		})
		return
	}
	btn := myui.ButtonBase(c).Size(32, 32).Radius(999).Center().
		Label("发送").Tooltip("发送").Background(m.Palette.Accent())
	if btn.Hovered() {
		btn.Background(m.Palette.AccentHover())
	}
	btn.Children(func() {
		myui.Icon(c, components.IconSend).FontSize(14).TextColor(m.Palette.AccentText())
	})
	if btn.Clicked() {
		m.Actions.Send(*m.Current.Draft)
	}
}
