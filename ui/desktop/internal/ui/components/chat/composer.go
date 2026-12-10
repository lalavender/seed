package chat

import (
	"fmt"
	"runtime"
	"strconv"
	"strings"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/session"
)

// Composer 渲染输入卡片、工具条、发送/停止与下方上下文行。
func Composer(c *myui.Context, m components.Model) {
	p := m.Palette
	var slashCommands []session.Command
	if m.Current.Slash != nil {
		if m.Actions.EnsureCommands != nil {
			m.Actions.EnsureCommands()
		}
		slashCommands = slashMatches(m)
	}
	hasTop := len(slashCommands) > 0 || m.Current.Slash == nil && m.Current.Mention != nil ||
		m.Current.Latest || len(m.Current.Queued) > 0
	myui.Column(c).Padding(10, 24, 8, 24).Children(func() {
		// 顶部候选区始终占同一个子节点位置；否则候选出现时输入框会重建，光标跳到末尾。
		top := myui.Column(c)
		top.Children(func() {
			first := true
			separate := func() {
				if !first {
					myui.Box(c).Height(8)
				}
				first = false
			}
			if m.Current.Slash != nil {
				if len(slashCommands) > 0 {
					separate()
					slashPalette(c, m, slashCommands)
				}
			} else if m.Current.Mention != nil {
				separate()
				mentionPalette(c, m)
			}
			if m.Current.Latest {
				separate()
				latestButton(c, m)
			}
			if len(m.Current.Queued) > 0 {
				separate()
				queuedStrip(c, m)
			}
			if hasTop {
				myui.Box(c).Height(8)
			}
		})
		card := components.ContentColumn(c).Background(p.Surface()).Radius(12).
			Border(1, p.Border())
		card.Children(func() {
			if len(m.Current.Images) > 0 {
				imageStrip(c, m)
			}
			in := myui.TextAreaBase(c, m.Current.Draft).
				Placeholder(composerPlaceholder(m)).Lines(2, 8).
				Padding(12, 12, 0, 12).AutoFocus().
				PlaceholderColor(p.Muted()).CaretColor(p.AccentInk()).
				SelectionColor(p.Selection())
			if _, end, ok := components.CommandToken(draftText(m.Current.Draft), m.Current.Commands); ok {
				in.TextRanges(myui.TextRange{Start: 0, End: end, Color: p.Command()})
			}
			in.OnPaste(func(text string) bool {
				if strings.TrimSpace(text) != "" || m.Actions.PasteImage == nil {
					return false
				}
				return m.Actions.PasteImage()
			})
			start, end := in.TextSelection()
			if m.Current.PendingCursor != nil {
				// 应用层刚替换了文本（如斜杠补全），把光标移到新位置；
				// k.SetText 会保留旧光标，输入框重建时不会自动跟到末尾。
				in.SetTextSelection(*m.Current.PendingCursor, *m.Current.PendingCursor)
				start, end = in.TextSelection()
			}
			if m.Actions.SetCursor != nil && (end != m.Current.Cursor || m.Current.PendingCursor != nil) {
				m.Actions.SetCursor(end)
			}
			atStart := start == 0 && end == 0
			in.OnTextKey(func(k myui.TextKey) bool {
				// 停止中不提交 Enter 或 Cmd/Ctrl+Enter，草稿留在输入框；Shift+Enter 仍可换行。
				if m.Current.Stopping && k.Key == myui.KeyEnter && k.Mods&myui.Shift == 0 {
					return true
				}
				if slash := m.Current.Slash; slash != nil && slash.Selected != nil {
					if matches := slashMatches(m); len(matches) > 0 {
						switch {
						case k.Key == myui.KeyUp && k.Mods == 0:
							m.Actions.MoveSlash(k.Text(), -1)
							return true
						case k.Key == myui.KeyDown && k.Mods == 0:
							m.Actions.MoveSlash(k.Text(), 1)
							return true
						case k.Key == myui.KeyEscape && k.Mods == 0:
							m.Actions.DismissSlash(k.Text())
							return true
						case (k.Key == myui.KeyTab || k.Key == myui.KeyEnter) && k.Mods == 0:
							if text := m.Actions.PickSlash(k.Text()); text != "" {
								k.SetText(text)
								return true
							}
						}
					}
				}
				if mention := m.Current.Mention; mention != nil && len(mention.Rows) > 0 {
					switch {
					case k.Key == myui.KeyUp && k.Mods == 0:
						m.Actions.MoveMention(k.Text(), -1)
						return true
					case k.Key == myui.KeyDown && k.Mods == 0:
						m.Actions.MoveMention(k.Text(), 1)
						return true
					case k.Key == myui.KeyEscape && k.Mods == 0:
						m.Actions.DismissMention(k.Text())
						return true
					case (k.Key == myui.KeyTab || k.Key == myui.KeyEnter) && k.Mods == 0:
						k.SetText(m.Actions.PickMention(k.Text(), -1))
						return true
					}
				}
				if k.Mods == 0 && m.Actions.History != nil {
					switch k.Key {
					case myui.KeyUp:
						if text, handled := m.Actions.History(k.Text(), -1, atStart); handled {
							k.SetText(text)
							return true
						}
					case myui.KeyDown:
						if text, handled := m.Actions.History(k.Text(), 1, atStart); handled {
							k.SetText(text)
							return true
						}
					}
				}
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
				if k.Key == myui.KeyEnter && k.Mods == myui.Cmd {
					m.Actions.SteerQueued()
					return true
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
				imageButton(c, m)
				approvalButton(c, m)
				myui.Spacer(c)
				if !m.Current.Compact {
					thinkingControl(c, m)
				}
				modelButton(c, m)
				sendButton(c, m)
			})
		})
		metaRow(c, m)
	})
}

// draftText 返回输入框的当前文本。
func draftText(draft *string) string {
	if draft == nil {
		return ""
	}
	return *draft
}

// slashQuery 返回光标前斜杠输入的查询；非斜杠或已输入参数时 active 为 false。
func slashQuery(m components.Model) (string, bool) {
	draft := m.Current.Draft
	if draft == nil {
		return "", false
	}
	return components.SlashQueryAt(*draft, m.Current.Cursor)
}

// slashMatches 返回与输入开头斜杠片段匹配的命令。
func slashMatches(m components.Model) []session.Command {
	query, active := slashQuery(m)
	if !active {
		return nil
	}
	return components.SlashMatches(m.Current.Commands, query)
}

// slashPalette 是输入区上方的斜杠命令候选；↑↓ 选择，Tab/Enter 补全。
func slashPalette(c *myui.Context, m components.Model, commands []session.Command) {
	view := m.Current.Slash
	if view == nil {
		return
	}
	p := m.Palette
	selected := 0
	if view.Selected != nil {
		selected = min(max(*view.Selected, 0), len(commands)-1)
	}
	panel := components.ContentColumn(c).Background(p.Surface()).Radius(8).
		Border(1, p.Border()).Padding(4).Clip()
	panel.Children(func() {
		if view.List != nil {
			view.List.Key = func(i int) any { return commands[i].Name }
		}
		visible := min(len(commands), candidateVisibleRows)
		myui.List(c, view.List, len(commands), func(i int) {
			slashRow(c, m, commands[i], i == selected)
		}).Height(float32(visible) * candidateRowHeight).Clip()
		myui.Row(c).FillWidth().Padding(4, 8, 2, 8).Children(func() {
			hint := fmt.Sprintf("%d 项 · ↑↓ 选择 · Tab/Enter 补全 · Esc 关闭", len(commands))
			if len(commands) > candidateVisibleRows {
				hint += " · 滚轮查看"
			}
			components.Micro(c, hint, p.Muted())
		})
	})
}

// slashRow 是候选弹层的一行：命令名、说明与来源，选中的一行高亮。
func slashRow(c *myui.Context, m components.Model, command session.Command, selected bool) {
	p := m.Palette
	row := myui.ButtonBase(c).FillWidth().Height(candidateRowHeight).
		Padding(0, 8).Radius(6).Label(command.Name)
	switch {
	case selected:
		row.Background(p.Selection())
	case row.Hovered():
		row.Background(p.SurfaceHover())
	}
	row.Children(func() {
		myui.Row(c).FillWidth().Gap(8).AlignItems(myui.Center).Children(func() {
			if selected {
				myui.Box(c).Width(2).Height(14).Radius(999).Background(p.Accent())
			} else {
				myui.Box(c).Width(2)
			}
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

// latestButton 是滚动离开末尾时出现在输入框正上方的回到最新按钮。
func latestButton(c *myui.Context, m components.Model) {
	p := m.Palette
	myui.Row(c).FillWidth().Justify(myui.Center).Children(func() {
		btn := myui.ButtonBase(c).Size(28, 28).Radius(999).Center().
			Label("回到最新").Tooltip("回到最新").
			Background(p.Surface()).Border(1, p.Border())
		if btn.Hovered() {
			btn.Background(p.SurfaceHover())
		}
		btn.Children(func() {
			myui.Icon(c, components.IconChevronDown).FontSize(12).TextColor(p.Muted())
		})
		btn.KeyShortcuts(myui.Cmd, myui.KeyEnd)
		if btn.Clicked() {
			m.Actions.JumpLatest()
		}
	})
}

// candidateRowHeight 是输入区上方候选行的固定高度。
const candidateRowHeight float32 = 30

// candidateVisibleRows 是候选弹层一屏显示的行数，其余用滚轮或方向键查看。
const candidateVisibleRows = 8

// mentionPalette 是输入区上方的 @ 文件候选；点击或按 Tab/Enter 插入路径。
// 候选超过一屏时可滚轮滚动，↑↓ 选择时会自动滚到可见行。
func mentionPalette(c *myui.Context, m components.Model) {
	view := m.Current.Mention
	p := m.Palette
	panel := components.ContentColumn(c).Background(p.Surface()).Radius(8).
		Border(1, p.Border()).Padding(4).Clip()
	panel.Children(func() {
		visible := min(len(view.Rows), candidateVisibleRows)
		myui.List(c, view.List, len(view.Rows), func(i int) {
			mentionRow(c, m, i, i == view.Selected)
		}).Height(float32(visible) * candidateRowHeight).Clip()
		myui.Row(c).FillWidth().Padding(4, 8, 2, 8).Children(func() {
			count := fmt.Sprintf("%d", len(view.Rows))
			if view.More {
				count += "+"
			}
			hint := count + " 项 · ↑↓ 选择 · Tab/Enter 插入 · Esc 关闭"
			if len(view.Rows) > candidateVisibleRows {
				hint += " · 滚轮查看"
			}
			components.Micro(c, hint, p.Muted())
		})
	})
}

// mentionRow 是候选弹层的一行：图标、名称与父目录，选中的一行高亮并带左侧强调条。
func mentionRow(c *myui.Context, m components.Model, index int, selected bool) {
	row := m.Current.Mention.Rows[index]
	p := m.Palette
	item := myui.ButtonBase(c).FillWidth().Height(candidateRowHeight).
		Padding(0, 8).Radius(6).Label("@" + row.Path)
	switch {
	case selected:
		item.Background(p.Selection())
	case item.Hovered():
		item.Background(p.SurfaceHover())
	}
	item.Children(func() {
		myui.Row(c).FillWidth().Gap(8).AlignItems(myui.Center).Children(func() {
			if selected {
				myui.Box(c).Width(2).Height(14).Radius(999).Background(p.Accent())
			} else {
				myui.Box(c).Width(2)
			}
			icon := components.IconFile
			color := p.Muted()
			if row.Dir {
				icon = components.IconFolder
				color = p.AccentInk()
			}
			myui.Icon(c, icon).FontSize(12).TextColor(color)
			myui.Text(c, row.Name).FontSize(12).TextColor(p.Text()).
				SingleLine().Grow(1)
			if row.Detail != "" {
				components.Mono(c, row.Detail, 9, p.Muted()).
					SingleLine().MaxWidth(260)
			}
		})
	})
	item.OnClick(func() {
		*m.Current.Draft = m.Actions.PickMention(*m.Current.Draft, index)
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
		if menu.Item("添加图片…").Chosen() {
			m.Actions.AttachImages()
		}
	})
}

func attachButton(c *myui.Context, m components.Model) {
	btn := components.IconButton(c, m.Palette, components.IconPaperclip, "添加文件", 28)
	btn.OnClick(m.Actions.AttachFiles)
}

func imageButton(c *myui.Context, m components.Model) {
	btn := components.IconButton(c, m.Palette, components.IconImage, "添加图片", 28)
	btn.OnClick(m.Actions.AttachImages)
}

// imageStrip 显示待发送图片的缩略图与移除按钮。
func imageStrip(c *myui.Context, m components.Model) {
	p := m.Palette
	myui.Row(c).FillWidth().Gap(6).Padding(10, 12, 0, 12).Clip().Children(func() {
		for i, image := range m.Current.Images {
			chip := myui.Row(c).Gap(6).AlignItems(myui.Center).Padding(3, 5).Radius(8).
				Background(p.SurfaceHover()).Border(1, p.Border())
			chip.Children(func() {
				if image.Source != nil {
					myui.Image(c, image.Source).Width(30).Height(30).Radius(4).Clip()
				}
				if !m.Current.Compact {
					myui.Text(c, image.Name).FontSize(10.5).TextColor(p.Muted()).
						MaxWidth(100).SingleLine()
				}
				close := components.IconButton(c, p, components.IconClose, "移除图片", 16)
				if close.Clicked() {
					m.Actions.RemoveImage(i)
				}
			})
		}
	})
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
	for i, level := range session.ThinkingLevels {
		if level == m.Current.ThinkingLevel {
			index = i
			break
		}
	}
	value := float64(index)
	group := myui.Row(c).Gap(6).AlignItems(myui.Center).Tooltip("思考强度")
	group.Children(func() {
		components.Micro(c, strings.ToUpper(session.ThinkingLevels[index]), p.Muted())
		slider := myui.SliderBase(c, &value, 0, float64(len(session.ThinkingLevels)-1)).
			Step(1).Width(72).Height(18)
		slider.Draw(func(painter *myui.Painter, r myui.Rect) {
			cy := r.Y + r.H/2
			span := float32(len(session.ThinkingLevels) - 1)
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
			if next >= len(session.ThinkingLevels) {
				next = len(session.ThinkingLevels) - 1
			}
			m.Actions.SetThinking(session.ThinkingLevels[next])
		}
	})
}

// metaRow 与输入卡片同宽对齐，显示工作区、分支与上下文状态。
func metaRow(c *myui.Context, m components.Model) {
	p := m.Palette
	meta := components.ContentColumn(c)
	meta.Children(func() {
		myui.Box(c).Height(8).FillWidth()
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

// composerPlaceholder 在生成中提示排队与插话快捷键。
func composerPlaceholder(m components.Model) string {
	if m.Current.Busy {
		return "Enter 排队 · " + steerHint()
	}
	return "给 seed 发消息…"
}

// steerHint 是插话发送全部排队消息的快捷键提示，按平台显示修饰键。
func steerHint() string {
	key := "Ctrl+Enter"
	if runtime.GOOS == "darwin" {
		key = "Cmd+Enter"
	}
	return key + " 插话发送全部排队消息"
}

// queuedStrip 在输入框上方显示待发送的排队消息，超过一屏时可滚动。
func queuedStrip(c *myui.Context, m components.Model) {
	p := m.Palette
	state := m.Current.Queue
	if state == nil {
		state = &myui.ListState{}
	}
	panel := components.ContentColumn(c).Background(p.Surface()).Radius(10).
		Border(1, p.Border()).Padding(4).Clip()
	panel.Children(func() {
		state.Key = func(i int) any { return i }
		visible := min(len(m.Current.Queued), queueVisibleRows)
		myui.List(c, state, len(m.Current.Queued), func(i int) {
			queuedRow(c, m, i, m.Current.Queued[i])
		}).Height(float32(visible) * queueRowHeight).Clip()
		if len(m.Current.Queued) > queueVisibleRows {
			myui.Row(c).FillWidth().Padding(2, 8).Children(func() {
				components.Micro(c, fmt.Sprintf("共 %d 条 · 滚轮查看", len(m.Current.Queued)), p.Muted())
			})
		}
	})
}

// queueVisibleRows 是排队条一屏显示的行数，其余用滚轮查看。
const queueVisibleRows = 4

// queueRowHeight 是排队条一行的固定高度。
const queueRowHeight float32 = 26

// queuedRow 是排队消息的一行：文本、图片数，以及编辑、删除、立即发送。
func queuedRow(c *myui.Context, m components.Model, index int, message components.QueuedMessage) {
	p := m.Palette
	row := myui.Row(c).FillWidth().Height(queueRowHeight).
		Gap(6).AlignItems(myui.Center).Padding(0, 6)
	row.Children(func() {
		text := message.Text
		if text == "" {
			text = "图片消息"
		}
		myui.Text(c, text).FontSize(12).TextColor(p.Text()).SingleLine().Grow(1)
		if message.ImageCount > 0 {
			components.Micro(c, fmt.Sprintf("%d 图", message.ImageCount), p.Muted())
		}
		edit := components.IconButton(c, p, components.IconPencil, "编辑排队消息", 22)
		if edit.Clicked() {
			m.Actions.EditQueued(index)
		}
		remove := components.IconButton(c, p, components.IconTrash, "删除排队消息", 22)
		if remove.Clicked() {
			m.Actions.RemoveQueued(index)
		}
		send := components.IconButton(c, p, components.IconSend, "立即插话发送", 22)
		send.Disabled(m.Current.Stopping || m.Current.Compacting)
		if send.Clicked() {
			m.Actions.SendQueued(index)
		}
	})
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
	empty := strings.TrimSpace(*m.Current.Draft) == "" && len(m.Current.Images) == 0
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
