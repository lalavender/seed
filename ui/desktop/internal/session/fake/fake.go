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
	catalog  session.ModelCatalog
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
		catalog:  builtinModelCatalog(),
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

// GetModelCatalog 返回内置目录与用户已经保存的自定义供应商。
func (c *Client) GetModelCatalog(ctx context.Context) (session.ModelCatalog, error) {
	if err := ctx.Err(); err != nil {
		return session.ModelCatalog{}, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return session.ModelCatalog{}, errors.New("fake：客户端已关闭")
	}
	return cloneModelCatalog(c.catalog), nil
}

// SaveCustomModel 更新内存目录里的一个自定义模型；留空的 API key 沿用已保存值。
func (c *Client) SaveCustomModel(ctx context.Context, input session.CustomProviderInput) (session.ModelCatalog, error) {
	if err := ctx.Err(); err != nil {
		return session.ModelCatalog{}, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return session.ModelCatalog{}, errors.New("fake：客户端已关闭")
	}
	if input.ID == "" || len(input.Models) == 0 {
		return session.ModelCatalog{}, errors.New("fake：缺少供应商或模型")
	}
	index := -1
	for i := range c.catalog.Custom {
		if c.catalog.Custom[i].ID == input.ID {
			index = i
			break
		}
	}
	if index < 0 {
		c.catalog.Custom = append(c.catalog.Custom, session.CustomProviderInfo{ID: input.ID})
		index = len(c.catalog.Custom) - 1
	}
	provider := &c.catalog.Custom[index]
	provider.Name = input.Name
	provider.BaseURL = input.BaseURL
	provider.API = input.API
	provider.BuiltIn = false
	if input.APIKey != "" {
		provider.HasAPIKey = true
	}
	builtIn := false
	for _, info := range c.catalog.Providers {
		if info.ID == provider.ID {
			builtIn = info.BuiltIn
			break
		}
	}
	for _, model := range input.Models {
		if model.ID == "" {
			return session.ModelCatalog{}, errors.New("fake：缺少模型 ID")
		}
		upsertCustomModel(&provider.Models, model)
		upsertModelInfo(&c.catalog.Models, session.ModelInfo{
			Provider:      provider.ID,
			ProviderName:  provider.Name,
			ID:            model.ID,
			Name:          model.Name,
			API:           provider.API,
			BuiltIn:       builtIn,
			Configured:    provider.HasAPIKey,
			Reasoning:     model.Reasoning,
			Input:         append([]string(nil), model.Input...),
			ContextWindow: model.ContextWindow,
			MaxTokens:     model.MaxTokens,
		})
	}
	upsertProviderInfo(&c.catalog.Providers, session.ProviderInfo{
		ID:         provider.ID,
		Name:       provider.Name,
		BuiltIn:    builtIn,
		Configured: provider.HasAPIKey,
		Source:     "custom",
	})
	return cloneModelCatalog(c.catalog), nil
}

// DeleteCustomProvider 从内存目录移除供应商及其模型。
func (c *Client) DeleteCustomProvider(ctx context.Context, providerID string) (session.ModelCatalog, error) {
	if err := ctx.Err(); err != nil {
		return session.ModelCatalog{}, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return session.ModelCatalog{}, errors.New("fake：客户端已关闭")
	}
	found := false
	kept := c.catalog.Custom[:0]
	for _, provider := range c.catalog.Custom {
		if provider.ID == providerID {
			found = true
			continue
		}
		kept = append(kept, provider)
	}
	c.catalog.Custom = kept
	providers := c.catalog.Providers[:0]
	for _, provider := range c.catalog.Providers {
		if provider.ID == providerID && !provider.BuiltIn {
			continue
		}
		providers = append(providers, provider)
	}
	c.catalog.Providers = providers
	models := c.catalog.Models[:0]
	for _, model := range c.catalog.Models {
		if model.Provider == providerID && !model.BuiltIn {
			continue
		}
		models = append(models, model)
	}
	c.catalog.Models = models
	if !found {
		return session.ModelCatalog{}, errors.New("fake：找不到要删除的自定义供应商")
	}
	return cloneModelCatalog(c.catalog), nil
}

// TestModel 返回固定结果；模型 ID 含 fail 时模拟连接失败。
func (c *Client) TestModel(ctx context.Context, provider, modelID string) (session.ModelTestResult, error) {
	if err := ctx.Err(); err != nil {
		return session.ModelTestResult{}, err
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.closed {
		return session.ModelTestResult{}, errors.New("fake：客户端已关闭")
	}
	found := false
	configured := false
	for _, model := range c.catalog.Models {
		if model.Provider == provider && model.ID == modelID {
			found = true
			configured = model.Configured
			break
		}
	}
	if !found {
		for _, custom := range c.catalog.Custom {
			if custom.ID != provider {
				continue
			}
			for _, model := range custom.Models {
				if model.ID == modelID {
					found = true
					configured = custom.HasAPIKey
					break
				}
			}
		}
	}
	if !found {
		return session.ModelTestResult{
			OK:        false,
			Error:     "找不到模型",
			LatencyMS: 5,
		}, nil
	}
	if !configured {
		return session.ModelTestResult{
			OK:        false,
			Error:     "供应商未配置凭据",
			LatencyMS: 5,
		}, nil
	}
	if strings.Contains(modelID, "fail") {
		return session.ModelTestResult{
			OK:        false,
			Error:     "连接失败：凭据无效",
			LatencyMS: 42,
		}, nil
	}
	return session.ModelTestResult{
		OK:        true,
		Message:   "连接成功",
		Text:      "fake: " + provider + "/" + modelID,
		LatencyMS: 12,
	}, nil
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

// cloneModelCatalog 复制模型目录，避免界面改动 fake 内部状态。
func cloneModelCatalog(catalog session.ModelCatalog) session.ModelCatalog {
	clone := session.ModelCatalog{
		Models:    append([]session.ModelInfo(nil), catalog.Models...),
		Providers: append([]session.ProviderInfo(nil), catalog.Providers...),
		Custom:    make([]session.CustomProviderInfo, 0, len(catalog.Custom)),
		Error:     catalog.Error,
	}
	for _, provider := range catalog.Custom {
		item := provider
		item.Models = append([]session.CustomModelInfo(nil), provider.Models...)
		clone.Custom = append(clone.Custom, item)
	}
	return clone
}

// upsertCustomModel 按模型 ID 更新或追加一个自定义模型。
func upsertCustomModel(models *[]session.CustomModelInfo, model session.CustomModelInfo) {
	for i := range *models {
		if (*models)[i].ID == model.ID {
			(*models)[i] = model
			return
		}
	}
	*models = append(*models, model)
}

// upsertModelInfo 按供应商与模型 ID 更新或追加一条模型记录。
func upsertModelInfo(models *[]session.ModelInfo, model session.ModelInfo) {
	for i := range *models {
		if (*models)[i].Provider == model.Provider && (*models)[i].ID == model.ID {
			(*models)[i] = model
			return
		}
	}
	*models = append(*models, model)
}

// upsertProviderInfo 按供应商 ID 更新或追加一条供应商记录。
func upsertProviderInfo(providers *[]session.ProviderInfo, provider session.ProviderInfo) {
	for i := range *providers {
		if (*providers)[i].ID == provider.ID {
			(*providers)[i] = provider
			return
		}
	}
	*providers = append(*providers, provider)
}

// builtinModelCatalog 是预览与测试用的模型目录。
func builtinModelCatalog() session.ModelCatalog {
	return session.ModelCatalog{
		Models: []session.ModelInfo{
			{
				Provider: "anthropic", ProviderName: "Anthropic", ID: "claude-sonnet-4-5",
				Name: "Sonnet 4.5", API: "anthropic-messages", BuiltIn: true, Configured: true,
				Reasoning: true, Input: []string{"text", "image"}, ContextWindow: 200000, MaxTokens: 64000,
			},
			{
				Provider: "openai", ProviderName: "OpenAI", ID: "gpt-5.1",
				Name: "GPT-5.1", API: "openai-responses", BuiltIn: true, Configured: false,
				Reasoning: true, Input: []string{"text", "image"}, ContextWindow: 400000, MaxTokens: 128000,
			},
			{
				Provider: "my-provider", ProviderName: "My Provider", ID: "my-model",
				Name: "My Model", API: "openai-completions", BuiltIn: false, Configured: true,
				ContextWindow: 128000, MaxTokens: 8192,
			},
		},
		Providers: []session.ProviderInfo{
			{ID: "anthropic", Name: "Anthropic", BuiltIn: true, Configured: true, Source: "oauth", Label: "Claude 订阅"},
			{ID: "openai", Name: "OpenAI", BuiltIn: true, Configured: false, Source: "env"},
			{ID: "my-provider", Name: "My Provider", BuiltIn: false, Configured: true, Source: "custom"},
		},
		Custom: []session.CustomProviderInfo{
			{
				ID: "my-provider", Name: "My Provider", BaseURL: "https://example.com/v1",
				API: "openai-completions", HasAPIKey: true,
				Models: []session.CustomModelInfo{
					{ID: "my-model", Name: "My Model", ContextWindow: 128000, MaxTokens: 8192},
				},
			},
		},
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
