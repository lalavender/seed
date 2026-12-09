package ui

import (
	"context"
	"fmt"
	"strings"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
	sessionui "seed-desktop/internal/ui/components/session"
)

// userRef 是转录中的一条用户消息，用于和会话条目按文本对齐。
type userRef struct {
	id   string
	text string
}

// branchPlan 是从某条助手回复分叉所需的信息。
type branchPlan struct {
	users []userRef
	// next 是回复之后的第一条用户消息；为空表示该回复是最后一条。
	next string
}

// branchPlanFor 找到助手回复之后的下一条用户消息；没有时使用当前叶节点分叉。
func branchPlanFor(blocks []domain.Block, assistantID string) (branchPlan, bool) {
	index := sessionui.BlockIndex(blocks, assistantID)
	if index < 0 || blocks[index].Kind != domain.BlockAssistant {
		return branchPlan{}, false
	}
	users := make([]userRef, 0)
	next := ""
	for i, block := range blocks {
		if block.Kind != domain.BlockUser {
			continue
		}
		users = append(users, userRef{id: block.ID, text: block.Text})
		if i > index && next == "" {
			next = block.ID
		}
	}
	return branchPlan{users: users, next: next}, true
}

// matchForkEntry 把转录中的用户块对齐到会话条目，返回 nextID 对应的 entryId。
// 从最近的消息向前匹配，跳过压缩后已不在转录中的旧条目。
func matchForkEntry(messages []session.ForkMessage, users []userRef, nextID string) (string, bool) {
	if nextID == "" {
		return "", false
	}
	mapping := make(map[string]string, len(users))
	forkIndex := len(messages) - 1
	for i := len(users) - 1; i >= 0; i-- {
		text := strings.TrimSpace(users[i].text)
		if text == "" {
			continue
		}
		for forkIndex >= 0 && strings.TrimSpace(messages[forkIndex].Text) != text {
			forkIndex--
		}
		if forkIndex < 0 {
			break
		}
		mapping[users[i].id] = messages[forkIndex].EntryID
		forkIndex--
	}
	entryID, ok := mapping[nextID]
	return entryID, ok
}

// forkReply 从指定助手回复所在轮次分叉会话，并切换当前会话到新分支。
func (a *app) forkReply(c *chat, assistantID string) {
	if a.busy(c) || c.forking {
		return
	}
	client := c.client
	if client == nil {
		c.pendingFork = assistantID
		a.ensure(c)
		return
	}
	plan, ok := branchPlanFor(c.state.Blocks, assistantID)
	if !ok {
		a.notice(c, "只能从助手回复分叉")
		return
	}
	c.forking = true
	go func() {
		if plan.next == "" {
			if err := client.Clone(context.Background()); err != nil {
				a.update(func() {
					c.forking = false
					a.fail(c, fmt.Errorf("分叉会话：%w", err))
				})
				return
			}
		} else {
			messages, err := client.ForkMessages(context.Background())
			if err != nil {
				a.update(func() {
					c.forking = false
					a.fail(c, fmt.Errorf("读取分叉位置：%w", err))
				})
				return
			}
			entryID, ok := matchForkEntry(messages, plan.users, plan.next)
			if !ok {
				a.update(func() {
					c.forking = false
					a.notice(c, "无法定位该回复的分叉点")
				})
				return
			}
			if err := client.Fork(context.Background(), entryID); err != nil {
				a.update(func() {
					c.forking = false
					a.fail(c, fmt.Errorf("分叉会话：%w", err))
				})
				return
			}
		}
		snap, err := client.Attach(context.Background())
		if err != nil {
			a.update(func() {
				c.forking = false
				a.fail(c, fmt.Errorf("重新附着分叉会话：%w", err))
			})
			return
		}
		a.update(func() {
			a.applyFork(c, client, snap)
		})
	}()
}

// applyFork 用新分支的快照替换当前会话状态，并让侧栏重新发现旧会话。
func (a *app) applyFork(c *chat, client session.Client, snap session.Snapshot) {
	if c.discarded.Load() || c.client != client {
		return
	}
	oldID := c.id
	c.forking = false
	c.connecting = false
	c.waiting = false
	c.stopping = false
	c.pendingPrompt = ""
	c.pendingModel = nil
	c.pendingThinking = ""
	c.pendingRename = nil
	c.pendingCommands = nil
	c.pendingCompact = nil
	c.pendingFork = ""
	c.historyLoaded = true
	c.images = nil
	c.pendingImages = nil
	c.draft = ""
	c.usage = session.ContextUsage{}
	c.expanded = make(map[string]bool)
	c.list = myui.ListState{}
	c.jump = sessionui.JumpState{}
	c.mention = mentionState{}
	c.slash = slashState{}
	c.commands = desktopCommands()
	c.commandsLoaded = false
	if snap.Meta.SessionPath != "" {
		c.sessionPath = snap.Meta.SessionPath
	}
	if snap.Meta.SessionID != "" {
		c.id = snap.Meta.SessionID
	}
	title := snap.Meta.Title
	if title == "" {
		title = "分叉会话"
	}
	c.title = title
	c.state = domain.Restore(snap.Messages)
	c.state.Title = title
	c.state.ThinkingLevel = snap.Meta.ThinkingLevel
	// 分叉后的快照没有子agent，旧的打开标记与详情页界面状态随之失效。
	c.subagentOpenID = ""
	c.subagentUI = nil
	c.history = historyFromBlocks(c.state.Blocks)
	c.historyIndex = -1
	c.historyDraft = ""
	c.models = append([]session.Model(nil), snap.Models...)
	if len(snap.Models) > 0 {
		a.knownModels = append([]session.Model(nil), snap.Models...)
	}
	if len(c.models) == 0 && snap.Meta.Model != "" {
		name := snap.Meta.ModelName
		if name == "" {
			name = snap.Meta.Model
		}
		c.models = []session.Model{{Provider: snap.Meta.Provider, ID: snap.Meta.Model, Name: name}}
	}
	c.model = 0
	if index := modelIndexOf(c.models, snap.Meta.Provider, snap.Meta.Model); index >= 0 {
		c.model = index
	}
	if a.selected == oldID {
		a.selected = c.id
	}
	a.refresh()
	go a.refreshWorkspace(c.workspace)
	go a.loadStats(c, client)
}
