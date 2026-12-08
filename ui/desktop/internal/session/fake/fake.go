// Package fake 实现 session.Client：回放 internal/rpc/fixtures 下的场景，
// 用于在真实 RPC 子进程接入前驱动界面。
package fake

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/rpc"
	"seed-desktop/internal/session"
)

// Config 配置回放来源与时序。
type Config struct {
	// FixtureDir 是包含 server.jsonl 的场景目录。
	FixtureDir string
	// Delay 是两条事件之间的间隔；为零时使用 15ms。
	Delay time.Duration
}

// Client 回放一个 fixture 场景；每个侧栏会话使用独立实例。
type Client struct {
	events   []domain.Event
	snapshot session.Snapshot
	plugins  session.PluginList
	delay    time.Duration

	mu         sync.Mutex
	out        chan domain.Event
	done       chan struct{}
	closed     bool
	active     bool
	cancel     context.CancelFunc
	activeDone chan struct{}
	wg         sync.WaitGroup
}

// New 读取场景的 server.jsonl 并创建客户端；响应行被忽略，只保留事件。
func New(cfg Config) (*Client, error) {
	if cfg.FixtureDir == "" {
		return nil, errors.New("fake：缺少 FixtureDir")
	}
	delay := cfg.Delay
	if delay <= 0 {
		delay = 15 * time.Millisecond
	}
	events, err := loadEvents(filepath.Join(cfg.FixtureDir, "server.jsonl"))
	if err != nil {
		return nil, err
	}
	return newWithEvents(events, delay), nil
}

// newWithEvents 用给定事件流构造客户端；浏览器预览使用同一构造器。
func newWithEvents(events []domain.Event, delay time.Duration) *Client {
	return &Client{
		events:   events,
		snapshot: builtinSnapshot(),
		plugins:  builtinPlugins(),
		delay:    delay,
		out:      make(chan domain.Event),
		done:     make(chan struct{}),
	}
}

// Attach 返回内置快照；fake 不发送线路命令。
func (c *Client) Attach(ctx context.Context) (session.Snapshot, error) {
	select {
	case <-ctx.Done():
		return session.Snapshot{}, ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return session.Snapshot{}, errors.New("fake：客户端已关闭")
	}
	return c.snapshot, nil
}

// Prompt 启动一次 fixture 回放；同一时刻只允许一条消息。
func (c *Client) Prompt(ctx context.Context, p session.Prompt) error {
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		return errors.New("fake：客户端已关闭")
	}
	if c.active {
		c.mu.Unlock()
		return errors.New("fake：上一条消息仍在生成")
	}
	replayCtx, cancel := context.WithCancel(ctx)
	done := make(chan struct{})
	c.active = true
	c.cancel = cancel
	c.activeDone = done
	c.wg.Add(1)
	c.mu.Unlock()
	go c.replay(replayCtx, p.Text, done)
	return nil
}

// Steer 接受生成中的 steering 消息；fake 只回放固定脚本，不改变回放内容。
func (c *Client) Steer(ctx context.Context, p session.Prompt) error {
	return c.acceptQueued(ctx)
}

// acceptQueued 校验连接状态；回放脚本没有表达插队消息的时序。
func (c *Client) acceptQueued(ctx context.Context) error {
	select {
	case <-ctx.Done():
		return ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return errors.New("fake：客户端已关闭")
	}
	return nil
}

// Abort 停止回放并发出本地中止事件。
func (c *Client) Abort(ctx context.Context) error {
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		return errors.New("fake：客户端已关闭")
	}
	cancel := c.cancel
	done := c.activeDone
	c.mu.Unlock()
	if cancel == nil {
		return nil
	}
	cancel()
	if done != nil {
		<-done
	}
	select {
	case c.out <- domain.Interrupted{}:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	case <-c.done:
		return nil
	}
}

// SetModel 记录模型选择；fake 不改变回放内容。
func (c *Client) SetModel(ctx context.Context, provider, modelID string) error {
	select {
	case <-ctx.Done():
		return ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return errors.New("fake：客户端已关闭")
	}
	c.snapshot.Meta.Provider = provider
	c.snapshot.Meta.Model = modelID
	for _, model := range c.snapshot.Models {
		if model.Provider == provider && model.ID == modelID {
			c.snapshot.Meta.ModelName = model.Name
			break
		}
	}
	return nil
}

// ApplyLaunch 应用新会话启动偏好，用于预览模拟真实进程的启动参数。
func (c *Client) ApplyLaunch(launch session.Launch) {
	if launch.Model == "" {
		return
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	c.snapshot.Meta.Provider = launch.Provider
	c.snapshot.Meta.Model = launch.Model
	for _, model := range c.snapshot.Models {
		if model.Provider == launch.Provider && model.ID == launch.Model {
			c.snapshot.Meta.ModelName = model.Name
			break
		}
	}
}

// Rename 记录新的会话名称；fake 不产生线路事件。
func (c *Client) Rename(ctx context.Context, name string) error {
	select {
	case <-ctx.Done():
		return ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return errors.New("fake：客户端已关闭")
	}
	c.snapshot.Meta.Title = name
	return nil
}

// ListSessions 返回空列表：回放场景不提供目录里的其它会话。
func (c *Client) ListSessions(ctx context.Context) ([]session.Entry, error) {
	select {
	case <-ctx.Done():
		return nil, ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return nil, errors.New("fake：客户端已关闭")
	}
	return nil, nil
}

// SessionMessages 返回空消息：回放场景里的子会话内容只来自 live 事件。
func (c *Client) SessionMessages(ctx context.Context, sessionPath string) ([]domain.Message, error) {
	select {
	case <-ctx.Done():
		return nil, ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return nil, errors.New("fake：客户端已关闭")
	}
	return nil, nil
}

// Stats 返回内置上下文用量，供预览与测试显示状态行。
func (c *Client) Stats(ctx context.Context) (session.ContextUsage, error) {
	select {
	case <-ctx.Done():
		return session.ContextUsage{}, ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return session.ContextUsage{}, errors.New("fake：客户端已关闭")
	}
	tokens := 148000
	percent := 74.0
	return session.ContextUsage{Tokens: &tokens, Window: 200000, Percent: &percent}, nil
}

// SetThinking 记录思考强度；fake 不产生线路事件。
func (c *Client) SetThinking(ctx context.Context, level string) error {
	select {
	case <-ctx.Done():
		return ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return errors.New("fake：客户端已关闭")
	}
	c.snapshot.Meta.ThinkingLevel = level
	return nil
}

// Compact 模拟手动压缩；fake 不产生事件。
func (c *Client) Compact(ctx context.Context, instructions string) error {
	select {
	case <-ctx.Done():
		return ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return errors.New("fake：客户端已关闭")
	}
	return nil
}

// ForkMessages 返回固定的一条分叉消息。
func (c *Client) ForkMessages(ctx context.Context) ([]session.ForkMessage, error) {
	select {
	case <-ctx.Done():
		return nil, ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return nil, errors.New("fake：客户端已关闭")
	}
	return []session.ForkMessage{{EntryID: "fixture-user", Text: "你好"}}, nil
}

// Fork 模拟在指定消息前分叉；fake 不改变回放内容。
func (c *Client) Fork(ctx context.Context, entryID string) error {
	select {
	case <-ctx.Done():
		return ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return errors.New("fake：客户端已关闭")
	}
	return nil
}

// Clone 模拟在当前叶节点分叉；fake 不改变回放内容。
func (c *Client) Clone(ctx context.Context) error {
	select {
	case <-ctx.Done():
		return ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return errors.New("fake：客户端已关闭")
	}
	return nil
}

// Commands 返回内置示例命令，供预览展示斜杠命令面板。
func (c *Client) Commands(ctx context.Context) ([]session.Command, error) {
	select {
	case <-ctx.Done():
		return nil, ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return nil, errors.New("fake：客户端已关闭")
	}
	return []session.Command{
		{Name: "review", Description: "审查当前改动", Source: "extension"},
		{Name: "skill:pdf", Description: "处理 PDF 文档", Source: "skill", SourcePath: "README.md"},
		{Name: "summarize", Description: "总结当前对话", Source: "prompt"},
	}, nil
}

// Plugins 返回内置的技能与扩展，供预览和测试驱动插件页。
func (c *Client) Plugins(ctx context.Context) (session.PluginList, error) {
	select {
	case <-ctx.Done():
		return session.PluginList{}, ctx.Err()
	default:
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return session.PluginList{}, errors.New("fake：客户端已关闭")
	}
	return clonePlugins(c.plugins), nil
}

// SetPluginEnabled 翻转内置资源的启用状态。
func (c *Client) SetPluginEnabled(ctx context.Context, kind session.PluginKind, path string, enabled bool) (session.PluginList, error) {
	if err := ctx.Err(); err != nil {
		return session.PluginList{}, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return session.PluginList{}, errors.New("fake：客户端已关闭")
	}
	found := false
	switch kind {
	case session.PluginKindSkill:
		for i := range c.plugins.Skills {
			if c.plugins.Skills[i].Path == path {
				c.plugins.Skills[i].Enabled = enabled
				found = true
			}
		}
	case session.PluginKindExtension:
		for i := range c.plugins.Extensions {
			if c.plugins.Extensions[i].Path == path {
				c.plugins.Extensions[i].Enabled = enabled
				found = true
			}
		}
	}
	if !found {
		return session.PluginList{}, errors.New("fake：找不到要修改的资源")
	}
	return clonePlugins(c.plugins), nil
}

// DeletePlugin 从内置清单移除资源。
func (c *Client) DeletePlugin(ctx context.Context, kind session.PluginKind, path string) (session.PluginList, error) {
	if err := ctx.Err(); err != nil {
		return session.PluginList{}, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return session.PluginList{}, errors.New("fake：客户端已关闭")
	}
	found := false
	switch kind {
	case session.PluginKindSkill:
		kept := c.plugins.Skills[:0]
		for _, item := range c.plugins.Skills {
			if item.Path == path {
				found = true
				continue
			}
			kept = append(kept, item)
		}
		c.plugins.Skills = kept
	case session.PluginKindExtension:
		kept := c.plugins.Extensions[:0]
		for _, item := range c.plugins.Extensions {
			if item.Path == path {
				found = true
				continue
			}
			kept = append(kept, item)
		}
		c.plugins.Extensions = kept
	}
	if !found {
		return session.PluginList{}, errors.New("fake：找不到要删除的资源")
	}
	return clonePlugins(c.plugins), nil
}

// AddSkill 在内置清单里加入一个技能。
func (c *Client) AddSkill(ctx context.Context, scope, sourcePath string) (session.PluginList, error) {
	if err := ctx.Err(); err != nil {
		return session.PluginList{}, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return session.PluginList{}, errors.New("fake：客户端已关闭")
	}
	name := filepath.Base(sourcePath)
	name = strings.TrimSuffix(name, filepath.Ext(name))
	c.plugins.Skills = append(c.plugins.Skills, session.PluginSkill{
		Name:        name,
		Description: "预览技能",
		Path:        filepath.Join(sourcePath, "SKILL.md"),
		Scope:       scope,
		Source:      "auto",
		Enabled:     true,
		Removable:   true,
	})
	return clonePlugins(c.plugins), nil
}

// Events 返回事件通道。
func (c *Client) Events() <-chan domain.Event {
	return c.out
}

// Close 停止回放并关闭事件通道；重复调用无效果。
func (c *Client) Close() error {
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		return nil
	}
	c.closed = true
	cancel := c.cancel
	c.mu.Unlock()
	if cancel != nil {
		cancel()
	}
	close(c.done)
	c.wg.Wait()
	close(c.out)
	return nil
}

// replay 按固定间隔把 fixture 事件送入通道，并响应取消与关闭。
func (c *Client) replay(ctx context.Context, text string, done chan struct{}) {
	defer c.wg.Done()
	defer close(done)
	defer func() {
		c.mu.Lock()
		c.active = false
		c.cancel = nil
		c.activeDone = nil
		c.mu.Unlock()
	}()
	for _, ev := range c.events {
		timer := time.NewTimer(c.delay)
		select {
		case <-c.done:
			timer.Stop()
			return
		case <-ctx.Done():
			timer.Stop()
			return
		case <-timer.C:
		}
		ev = rewriteUserText(ev, text)
		select {
		case c.out <- ev:
		case <-c.done:
			return
		case <-ctx.Done():
			return
		}
	}
}

// loadEvents 读取 JSONL 并只保留事件记录。
func loadEvents(path string) ([]domain.Event, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("fake：读取 fixture：%w", err)
	}
	var events []domain.Event
	for _, line := range strings.Split(string(data), "\n") {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		rec, err := rpc.DecodeLine([]byte(line))
		if err != nil {
			return nil, fmt.Errorf("fake：%w", err)
		}
		if rec.Kind == rpc.KindEvent {
			events = append(events, rec.Event)
		}
	}
	if len(events) == 0 {
		return nil, fmt.Errorf("fake：%s 中没有事件", path)
	}
	return events, nil
}

// rewriteUserText 让 fixture 里的用户消息与界面实际输入一致。
func rewriteUserText(ev domain.Event, text string) domain.Event {
	if text == "" {
		return ev
	}
	switch e := ev.(type) {
	case domain.MessageStarted:
		if e.Message.Role == domain.RoleUser {
			e.Message.Text = text
			return e
		}
	case domain.MessageEnded:
		if e.Message.Role == domain.RoleUser {
			e.Message.Text = text
			return e
		}
	case domain.AgentEnded:
		messages := append([]domain.Message(nil), e.Messages...)
		for i := range messages {
			if messages[i].Role == domain.RoleUser {
				messages[i].Text = text
			}
		}
		e.Messages = messages
		return e
	}
	return ev
}

// clonePlugins 复制清单，避免界面状态与 fake 内部状态共享切片。
func clonePlugins(list session.PluginList) session.PluginList {
	return session.PluginList{
		Skills:     append([]session.PluginSkill(nil), list.Skills...),
		Extensions: append([]session.PluginExtension(nil), list.Extensions...),
	}
}

// builtinPlugins 是预览用的技能与扩展清单。
func builtinPlugins() session.PluginList {
	return session.PluginList{
		Skills: []session.PluginSkill{
			{Name: "pdf", Description: "处理 PDF 文档的读取与填写", Path: "~/.agents/skills/pdf/SKILL.md", Scope: session.PluginScopeGlobal, Source: "auto", Enabled: true, Removable: true},
			{Name: "review", Description: "按仓库约定审查改动", Path: "~/Documents/my-pi/.agents/skills/review/SKILL.md", Scope: session.PluginScopeProject, Source: "auto", Enabled: false, Removable: true},
		},
		Extensions: []session.PluginExtension{
			{Name: "agent_trace", Path: "~/Documents/my-pi/.seed/extensions/agent_trace.py", Scope: session.PluginScopeProject, Source: "auto", Enabled: true, Removable: true},
		},
	}
}

// builtinSnapshot 是 Attach 返回的小型内置历史。
func builtinSnapshot() session.Snapshot {
	return session.Snapshot{
		Meta: session.Meta{
			SessionID:     "fake-text-stream",
			Title:         "TUI 差分渲染分析",
			Workspace:     "~/Documents/my-pi",
			Provider:      "anthropic",
			Model:         "claude-sonnet-4-5",
			ModelName:     "Sonnet 4.5",
			ThinkingLevel: "medium",
		},
		Models: []session.Model{
			{Provider: "anthropic", ID: "claude-sonnet-4-5", Name: "Sonnet 4.5"},
			{Provider: "openai", ID: "gpt-5.1", Name: "GPT-5.1"},
		},
		Messages: []domain.Message{
			{Role: domain.RoleUser, Text: "分析 ui/tui 的差分渲染，然后把结论写成文档"},
			{
				Role:       domain.RoleAssistant,
				Thinking:   "先定位 previousLines 的读写点，再看滚动与清屏条件，最后用一次流式输出验证差分范围。",
				Text:       "先定位 `previousLines` 的读写点，再用一次流式输出验证差分范围。",
				StopReason: "stop",
			},
			{Role: domain.RoleToolResult, ToolCallID: "call_seed", ToolName: "read", Text: "docs/tui-why.md · 120 行"},
			{
				Role: domain.RoleAssistant,
				Text: "先跑一遍测试确认基线。",
				ToolCalls: []domain.ToolCall{
					{ID: "call_bash", Name: "bash", Arguments: "go test ./ui/tui/..."},
				},
			},
			{Role: domain.RoleToolResult, ToolCallID: "call_bash", ToolName: "bash", Text: "ok  seed/ui/tui  0.84s"},
			{
				Role: domain.RoleAssistant,
				Text: "## 结论\n\n差分渲染是**行级**的：每帧只重写 `first_changed..last_changed`。\n\n" +
					"| 机制 | 位置 | 作用 |\n| --- | --- | --- |\n" +
					"| 行缓存 | `tui.py:1147` | 保存上一帧每行文本 |\n" +
					"| 区间计算 | `tui.py:1153` | 找出需要重写的行 |\n" +
					"| 整行擦写 | `tui.py:1283` | 处理行内任意变化 |\n\n" +
					"```py\nfirst, last = changed_range(previous_lines, lines)\nif first <= last:\n    redraw(first, last)\n```\n\n" +
					"字符级 diff 的复杂度不值得，行是不可分单元。",
				StopReason: "stop",
			},
		},
	}
}
