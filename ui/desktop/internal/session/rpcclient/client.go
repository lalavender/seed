// Package rpcclient 把 seed --mode rpc 子进程实现为 session.Client。
// 线路格式由 internal/rpc 解码；本包只负责进程、请求关联与事件转发。
package rpcclient

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/rpc"
	"seed-desktop/internal/session"
)

const (
	requestTimeout    = 30 * time.Second
	compactionTimeout = 2 * time.Minute
	shutdownGrace     = 5 * time.Second
	// 最多 4 张 3MB 图片，base64 后单行可能超过 16MB；与历史读取上限保持一致。
	maxLineBytes    = 64 << 20
	eventsBuffer    = 4096
	stderrTailBytes = 8 << 10
)

// Options 配置 seed 子进程。
type Options struct {
	// Command 是启动 seed 的基础命令，如 ["seed"] 或 ["uv","run","--no-sync","seed"]。
	Command []string
	// Dir 是子进程工作目录，也是会话所属工作区。
	Dir string
	// SessionPath 是要附着的会话文件；为空表示新会话。
	SessionPath string
	// ExtraArgs 是追加在 --mode rpc 之前的额外参数，如 --no-session。
	ExtraArgs []string
	// Launch 是新会话的模型与思考强度启动参数。
	Launch session.Launch
	// Env 是附加环境变量。
	Env []string
}

// Client 是一个运行中的 seed RPC 子进程。
type Client struct {
	cmd        *exec.Cmd
	stdin      io.WriteCloser
	dir        string
	events     chan domain.Event
	stderr     *tailBuffer
	stderrDone chan struct{}
	readDone   chan struct{}

	mu      sync.Mutex
	writeMu sync.Mutex
	pending map[string]chan rpc.Response
	closed  bool
	exitErr error
	nextID  atomic.Int64

	queueMu     sync.Mutex
	queueCond   *sync.Cond
	queue       []domain.Event
	queueClosed bool

	done      chan struct{}
	doneOnce  sync.Once
	closeOnce sync.Once
}

// buildArgs 组合 seed 启动参数：额外参数、模式、预选与附着会话。
func buildArgs(opts Options) []string {
	args := append([]string{}, opts.Command[1:]...)
	args = append(args, opts.ExtraArgs...)
	if opts.Launch.Ephemeral {
		args = append(args, "--no-session")
	}
	args = append(args, "--mode", "rpc")
	if opts.Launch.Model != "" {
		if opts.Launch.Provider != "" {
			args = append(args, "--provider", opts.Launch.Provider)
		}
		args = append(args, "--model", opts.Launch.Model)
	}
	if opts.SessionPath != "" {
		args = append(args, "--session", opts.SessionPath)
	}
	return args
}

// New 启动子进程并开始读取事件。
func New(opts Options) (*Client, error) {
	if len(opts.Command) == 0 {
		return nil, errors.New("rpcclient：缺少 seed 命令")
	}
	args := buildArgs(opts)
	cmd := exec.Command(opts.Command[0], args...)
	cmd.Dir = opts.Dir
	if len(opts.Env) > 0 {
		cmd.Env = append(os.Environ(), opts.Env...)
	}
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return nil, fmt.Errorf("连接 seed 输入：%w", err)
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return nil, fmt.Errorf("连接 seed 输出：%w", err)
	}
	stderr, err := cmd.StderrPipe()
	if err != nil {
		return nil, fmt.Errorf("连接 seed 错误输出：%w", err)
	}
	prepareProcess(cmd)
	if err := cmd.Start(); err != nil {
		return nil, fmt.Errorf("启动 seed：%w", err)
	}
	c := &Client{
		cmd:        cmd,
		stdin:      stdin,
		dir:        opts.Dir,
		events:     make(chan domain.Event, eventsBuffer),
		stderr:     &tailBuffer{limit: stderrTailBytes},
		stderrDone: make(chan struct{}),
		readDone:   make(chan struct{}),
		pending:    map[string]chan rpc.Response{},
		done:       make(chan struct{}),
	}
	c.queueCond = sync.NewCond(&c.queueMu)
	go c.relay()
	go c.read(stdout)
	go c.drainStderr(stderr)
	go c.wait()
	return c, nil
}

// SessionEntry 是 list_sessions 返回的一条会话元数据。
type SessionEntry struct {
	Path string
	ID   string
	Cwd  string
	Name string
	// ParentSessionPath 指向父会话文件；fork 分支也有它。
	ParentSessionPath string
	// ParentSessionKind 是父会话关系种类的自由字符串；空表示用户可见分支（fork）。
	ParentSessionKind string
	// Status 与 Model 是会话的通用属性，由服务端从会话内容推断。
	Status       string
	Model        *SessionModel
	FirstMessage string
	MessageCount int
	Created      time.Time
	Modified     time.Time
}

// SessionModel 是会话最后使用的模型标识。
type SessionModel struct {
	Provider string
	ID       string
}

// ListSessions 启动一次 seed 子进程拉取会话列表后关闭。
func ListSessions(ctx context.Context, opts Options) ([]SessionEntry, error) {
	client, err := New(opts)
	if err != nil {
		return nil, err
	}
	defer func() { _ = client.Close() }()
	resp, err := client.request(ctx, map[string]any{"type": "list_sessions"})
	if err != nil {
		return nil, err
	}
	return decodeSessionEntries(resp)
}

// ListSessions 返回当前会话目录下的会话元数据；界面据此投影出内部子会话。
func (c *Client) ListSessions(ctx context.Context) ([]session.Entry, error) {
	resp, err := c.request(ctx, map[string]any{"type": "list_sessions"})
	if err != nil {
		return nil, err
	}
	entries, err := decodeSessionEntries(resp)
	if err != nil {
		return nil, err
	}
	out := make([]session.Entry, 0, len(entries))
	for _, entry := range entries {
		modelProvider, modelID := "", ""
		if entry.Model != nil {
			modelProvider, modelID = entry.Model.Provider, entry.Model.ID
		}
		out = append(out, session.Entry{
			ID:                entry.ID,
			Path:              entry.Path,
			Title:             entry.DisplayTitle(),
			ParentSessionPath: entry.ParentSessionPath,
			ParentSessionKind: entry.ParentSessionKind,
			Status:            entry.Status,
			ModelProvider:     modelProvider,
			ModelID:           modelID,
			Modified:          entry.Modified,
		})
	}
	return out, nil
}

// decodeSessionEntries 解码 list_sessions 响应数据。
func decodeSessionEntries(resp rpc.Response) ([]SessionEntry, error) {
	var data struct {
		Sessions []struct {
			Path              string `json:"path"`
			ID                string `json:"id"`
			Cwd               string `json:"cwd"`
			Created           string `json:"created"`
			Modified          string `json:"modified"`
			MessageCount      int    `json:"messageCount"`
			Name              string `json:"name"`
			FirstMessage      string `json:"firstMessage"`
			ParentSessionPath string `json:"parentSessionPath"`
			ParentSessionKind string `json:"parentSessionKind"`
			Status            string `json:"status"`
			Model             *struct {
				Provider string `json:"provider"`
				ID       string `json:"id"`
			} `json:"model"`
		} `json:"sessions"`
	}
	if err := json.Unmarshal(resp.Data, &data); err != nil {
		return nil, fmt.Errorf("解码会话列表：%w", err)
	}
	entries := make([]SessionEntry, 0, len(data.Sessions))
	for _, w := range data.Sessions {
		entry := SessionEntry{
			Path:              w.Path,
			ID:                w.ID,
			Cwd:               w.Cwd,
			Name:              w.Name,
			FirstMessage:      w.FirstMessage,
			MessageCount:      w.MessageCount,
			ParentSessionPath: w.ParentSessionPath,
			ParentSessionKind: w.ParentSessionKind,
			Status:            w.Status,
		}
		if w.Model != nil {
			entry.Model = &SessionModel{Provider: w.Model.Provider, ID: w.Model.ID}
		}
		entry.Created, _ = time.Parse(time.RFC3339, w.Created)
		entry.Modified, _ = time.Parse(time.RFC3339, w.Modified)
		entries = append(entries, entry)
	}
	return entries, nil
}

// Attach 通过 hello/get_state/get_messages 构建初始快照。
func (c *Client) Attach(ctx context.Context) (session.Snapshot, error) {
	hello, err := c.request(ctx, map[string]any{"type": "hello"})
	if err != nil {
		return session.Snapshot{}, err
	}
	var info struct {
		ProtocolVersion int `json:"protocolVersion"`
	}
	if err := json.Unmarshal(hello.Data, &info); err != nil {
		return session.Snapshot{}, fmt.Errorf("解码 hello：%w", err)
	}
	if info.ProtocolVersion < 1 {
		return session.Snapshot{}, fmt.Errorf("不支持的 RPC 协议版本：%d", info.ProtocolVersion)
	}
	stateResp, err := c.request(ctx, map[string]any{"type": "get_state"})
	if err != nil {
		return session.Snapshot{}, err
	}
	var state struct {
		Model struct {
			Provider string `json:"provider"`
			ID       string `json:"id"`
			Name     string `json:"name"`
		} `json:"model"`
		ThinkingLevel string `json:"thinkingLevel"`
		SessionID     string `json:"sessionId"`
		SessionFile   string `json:"sessionFile"`
		SessionName   string `json:"sessionName"`
	}
	if err := json.Unmarshal(stateResp.Data, &state); err != nil {
		return session.Snapshot{}, fmt.Errorf("解码会话状态：%w", err)
	}
	msgsResp, err := c.request(ctx, map[string]any{"type": "get_messages"})
	if err != nil {
		return session.Snapshot{}, err
	}
	messages, err := rpc.DecodeMessages(msgsResp.Data)
	if err != nil {
		return session.Snapshot{}, err
	}
	title := strings.TrimSpace(state.SessionName)
	if title == "" {
		title = firstUserLine(messages)
	}
	return session.Snapshot{
		Meta: session.Meta{
			SessionID:     state.SessionID,
			SessionPath:   state.SessionFile,
			Title:         title,
			Workspace:     c.dir,
			Provider:      state.Model.Provider,
			Model:         state.Model.ID,
			ModelName:     state.Model.Name,
			ThinkingLevel: state.ThinkingLevel,
		},
		Models:   c.availableModels(ctx),
		Messages: messages,
	}, nil
}

// availableModels 拉取可切换的聊天模型；失败时返回空列表，由界面回退当前模型。
func (c *Client) availableModels(ctx context.Context) []session.Model {
	resp, err := c.request(ctx, map[string]any{"type": "get_available_models"})
	if err != nil {
		return nil
	}
	var data struct {
		Models []struct {
			Provider string `json:"provider"`
			ID       string `json:"id"`
			Name     string `json:"name"`
			Type     string `json:"type"`
		} `json:"models"`
	}
	if json.Unmarshal(resp.Data, &data) != nil {
		return nil
	}
	models := make([]session.Model, 0, len(data.Models))
	for _, model := range data.Models {
		if model.Type != "" && model.Type != "chat" {
			continue
		}
		models = append(models, session.Model{
			Provider: model.Provider,
			ID:       model.ID,
			Name:     model.Name,
		})
	}
	return models
}

// Prompt 发送一条用户消息；流式回复经 Events 下发。
func (c *Client) Prompt(ctx context.Context, p session.Prompt) error {
	_, err := c.request(ctx, promptCommand("prompt", p))
	return err
}

// Steer 在生成中插入一条 steering 消息：当前回合结束后、下次模型请求前投递。
func (c *Client) Steer(ctx context.Context, p session.Prompt) error {
	_, err := c.request(ctx, promptCommand("steer", p))
	return err
}

// promptCommand 把用户消息编码为线路命令；prompt 与 steer 共用相同形状。
func promptCommand(kind string, p session.Prompt) map[string]any {
	command := map[string]any{"type": kind, "message": p.Text}
	if len(p.Images) > 0 {
		images := make([]map[string]string, len(p.Images))
		for i, image := range p.Images {
			images[i] = map[string]string{
				"type":     "image",
				"data":     base64.StdEncoding.EncodeToString(image.Data),
				"mimeType": image.MimeType,
			}
		}
		command["images"] = images
	}
	return command
}

// Abort 中止当前生成。
func (c *Client) Abort(ctx context.Context) error {
	_, err := c.request(ctx, map[string]any{"type": "abort"})
	return err
}

// SetModel 切换当前会话的模型。
func (c *Client) SetModel(ctx context.Context, provider, modelID string) error {
	_, err := c.request(ctx, map[string]any{
		"type":     "set_model",
		"provider": provider,
		"modelId":  modelID,
	})
	return err
}

// Rename 设置会话名称。
func (c *Client) Rename(ctx context.Context, name string) error {
	_, err := c.request(ctx, map[string]any{"type": "set_session_name", "name": name})
	return err
}

// SessionMessages 读取另一个会话的完整消息，形状与 get_messages 相同。
func (c *Client) SessionMessages(ctx context.Context, sessionPath string) ([]domain.Message, error) {
	resp, err := c.request(ctx, map[string]any{
		"type":        "get_session_messages",
		"sessionPath": sessionPath,
	})
	if err != nil {
		return nil, err
	}
	return rpc.DecodeMessages(resp.Data)
}

// Stats 拉取上下文用量；压缩后 tokens/percent 为 null，界面显示未知。
func (c *Client) Stats(ctx context.Context) (session.ContextUsage, error) {
	resp, err := c.request(ctx, map[string]any{"type": "get_session_stats"})
	if err != nil {
		return session.ContextUsage{}, err
	}
	var data struct {
		ContextUsage *struct {
			Tokens        *int     `json:"tokens"`
			ContextWindow int      `json:"contextWindow"`
			Percent       *float64 `json:"percent"`
		} `json:"contextUsage"`
	}
	if err := json.Unmarshal(resp.Data, &data); err != nil {
		return session.ContextUsage{}, fmt.Errorf("解码会话统计：%w", err)
	}
	if data.ContextUsage == nil {
		return session.ContextUsage{}, nil
	}
	return session.ContextUsage{
		Tokens:  data.ContextUsage.Tokens,
		Window:  data.ContextUsage.ContextWindow,
		Percent: data.ContextUsage.Percent,
	}, nil
}

// SetThinking 设置思考强度。
func (c *Client) SetThinking(ctx context.Context, level string) error {
	_, err := c.request(ctx, map[string]any{"type": "set_thinking_level", "level": level})
	return err
}

// Compact 手动压缩当前会话上下文；压缩可能超过普通请求时限。
func (c *Client) Compact(ctx context.Context, instructions string) error {
	command := map[string]any{"type": "compact"}
	if instructions != "" {
		command["customInstructions"] = instructions
	}
	_, err := c.requestWithTimeout(ctx, command, compactionTimeout)
	return err
}

// ForkMessages 返回可供分叉的用户消息。
func (c *Client) ForkMessages(ctx context.Context) ([]session.ForkMessage, error) {
	resp, err := c.request(ctx, map[string]any{"type": "get_fork_messages"})
	if err != nil {
		return nil, err
	}
	var data struct {
		Messages []struct {
			EntryID string `json:"entryId"`
			Text    string `json:"text"`
		} `json:"messages"`
	}
	if err := json.Unmarshal(resp.Data, &data); err != nil {
		return nil, fmt.Errorf("解码分叉消息：%w", err)
	}
	messages := make([]session.ForkMessage, 0, len(data.Messages))
	for _, message := range data.Messages {
		if message.EntryID == "" {
			continue
		}
		messages = append(messages, session.ForkMessage{
			EntryID: message.EntryID,
			Text:    message.Text,
		})
	}
	return messages, nil
}

// Fork 在指定用户消息之前创建新分支。
func (c *Client) Fork(ctx context.Context, entryID string) error {
	_, err := c.request(ctx, map[string]any{"type": "fork", "entryId": entryID})
	return err
}

// Clone 在当前叶节点创建新分支。
func (c *Client) Clone(ctx context.Context) error {
	_, err := c.request(ctx, map[string]any{"type": "clone"})
	return err
}

// Commands 拉取可通过提示词触发的斜杠命令。
func (c *Client) Commands(ctx context.Context) ([]session.Command, error) {
	resp, err := c.request(ctx, map[string]any{"type": "get_commands"})
	if err != nil {
		return nil, err
	}
	var data struct {
		Commands []struct {
			Name        string `json:"name"`
			Description string `json:"description"`
			Source      string `json:"source"`
			SourceInfo  struct {
				Path string `json:"path"`
			} `json:"sourceInfo"`
		} `json:"commands"`
	}
	if err := json.Unmarshal(resp.Data, &data); err != nil {
		return nil, fmt.Errorf("解码命令列表：%w", err)
	}
	commands := make([]session.Command, 0, len(data.Commands))
	for _, cmd := range data.Commands {
		if cmd.Name == "" {
			continue
		}
		commands = append(commands, session.Command{
			Name:        cmd.Name,
			Description: cmd.Description,
			Source:      cmd.Source,
			SourcePath:  cmd.SourceInfo.Path,
		})
	}
	return commands, nil
}

// pluginSkillWire 是 list_plugins 响应里的技能行。
type pluginSkillWire struct {
	Name        string `json:"name"`
	Description string `json:"description"`
	Path        string `json:"path"`
	Scope       string `json:"scope"`
	Source      string `json:"source"`
	Enabled     bool   `json:"enabled"`
	Removable   bool   `json:"removable"`
}

// pluginExtensionWire 是 list_plugins 响应里的扩展行。
type pluginExtensionWire struct {
	Name      string `json:"name"`
	Path      string `json:"path"`
	Scope     string `json:"scope"`
	Source    string `json:"source"`
	Enabled   bool   `json:"enabled"`
	Removable bool   `json:"removable"`
}

// pluginListWire 是 list_plugins 及插件变更命令的响应数据。
type pluginListWire struct {
	Skills     []pluginSkillWire     `json:"skills"`
	Extensions []pluginExtensionWire `json:"extensions"`
}

// decodePluginList 把响应数据转换为会话层清单。
func decodePluginList(resp rpc.Response) (session.PluginList, error) {
	var wire pluginListWire
	if err := json.Unmarshal(resp.Data, &wire); err != nil {
		return session.PluginList{}, fmt.Errorf("解码插件清单：%w", err)
	}
	list := session.PluginList{
		Skills:     make([]session.PluginSkill, 0, len(wire.Skills)),
		Extensions: make([]session.PluginExtension, 0, len(wire.Extensions)),
	}
	for _, item := range wire.Skills {
		list.Skills = append(list.Skills, session.PluginSkill{
			Name:        item.Name,
			Description: item.Description,
			Path:        item.Path,
			Scope:       item.Scope,
			Source:      item.Source,
			Enabled:     item.Enabled,
			Removable:   item.Removable,
		})
	}
	for _, item := range wire.Extensions {
		list.Extensions = append(list.Extensions, session.PluginExtension{
			Name:      item.Name,
			Path:      item.Path,
			Scope:     item.Scope,
			Source:    item.Source,
			Enabled:   item.Enabled,
			Removable: item.Removable,
		})
	}
	return list, nil
}

// pluginRequest 发送插件命令并解码返回的完整清单。
func (c *Client) pluginRequest(ctx context.Context, command map[string]any) (session.PluginList, error) {
	resp, err := c.request(ctx, command)
	if err != nil {
		return session.PluginList{}, err
	}
	return decodePluginList(resp)
}

// Plugins 列出当前工作区的技能与扩展。
func (c *Client) Plugins(ctx context.Context) (session.PluginList, error) {
	return c.pluginRequest(ctx, map[string]any{"type": "list_plugins"})
}

// SetPluginEnabled 启用或禁用技能/扩展。
func (c *Client) SetPluginEnabled(ctx context.Context, kind session.PluginKind, path string, enabled bool) (session.PluginList, error) {
	return c.pluginRequest(ctx, map[string]any{
		"type":    "set_plugin_enabled",
		"kind":    string(kind),
		"path":    path,
		"enabled": enabled,
	})
}

// DeletePlugin 删除技能/扩展。
func (c *Client) DeletePlugin(ctx context.Context, kind session.PluginKind, path string) (session.PluginList, error) {
	return c.pluginRequest(ctx, map[string]any{
		"type": "delete_plugin",
		"kind": string(kind),
		"path": path,
	})
}

// AddSkill 把来源复制到全局或项目的技能目录。
func (c *Client) AddSkill(ctx context.Context, scope, sourcePath string) (session.PluginList, error) {
	return c.pluginRequest(ctx, map[string]any{
		"type":       "add_skill",
		"scope":      scope,
		"sourcePath": sourcePath,
	})
}

// Events 返回规范化事件流；Close 或进程退出后通道关闭。
func (c *Client) Events() <-chan domain.Event {
	return c.events
}

// Close 关闭输入让 seed 正常退出；超时后强杀，并关闭事件通道。
func (c *Client) Close() error {
	c.closeOnce.Do(func() {
		c.mu.Lock()
		c.closed = true
		c.mu.Unlock()
		_ = c.stdin.Close()
		select {
		case <-c.done:
		case <-time.After(shutdownGrace):
			killProcessTree(c.cmd)
			<-c.done
		}
		c.closeEvents()
	})
	return nil
}

// request 发送命令并等待同 id 的响应；事件由读取协程另行投递。
func (c *Client) request(ctx context.Context, command map[string]any) (rpc.Response, error) {
	return c.requestWithTimeout(ctx, command, requestTimeout)
}

// requestWithTimeout 发送命令并按指定上限等待响应。
func (c *Client) requestWithTimeout(ctx context.Context, command map[string]any, timeout time.Duration) (rpc.Response, error) {
	id := fmt.Sprintf("d%d", c.nextID.Add(1))
	command["id"] = id
	data, err := json.Marshal(command)
	if err != nil {
		return rpc.Response{}, fmt.Errorf("编码命令：%w", err)
	}
	ch := make(chan rpc.Response, 1)
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		return rpc.Response{}, errors.New("客户端已关闭")
	}
	c.pending[id] = ch
	c.mu.Unlock()
	defer func() {
		c.mu.Lock()
		delete(c.pending, id)
		c.mu.Unlock()
	}()
	c.writeMu.Lock()
	_, err = c.stdin.Write(append(data, '\n'))
	c.writeMu.Unlock()
	if err != nil {
		return rpc.Response{}, fmt.Errorf("发送命令：%w", err)
	}
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	select {
	case resp := <-ch:
		if !resp.Success {
			message := strings.TrimSpace(resp.Error)
			if message == "" {
				message = "命令失败"
			}
			return resp, fmt.Errorf("%s：%s", command["type"], message)
		}
		return resp, nil
	case <-ctx.Done():
		return rpc.Response{}, ctx.Err()
	case <-c.done:
		return rpc.Response{}, c.exitError(fmt.Sprintf("%v", command["type"]))
	case <-timer.C:
		message := fmt.Sprintf("%v：等待响应超时", command["type"])
		if tail := strings.TrimSpace(c.stderr.String()); tail != "" {
			message += "：" + tail
		}
		return rpc.Response{}, errors.New(message)
	}
}

// exitError 把进程退出原因与 stderr 尾部组合为错误。
func (c *Client) exitError(command string) error {
	c.mu.Lock()
	err := c.exitErr
	c.mu.Unlock()
	tail := strings.TrimSpace(c.stderr.String())
	switch {
	case err != nil && tail != "":
		return fmt.Errorf("%s：seed 进程已退出（%v）：%s", command, err, tail)
	case err != nil:
		return fmt.Errorf("%s：seed 进程已退出（%v）", command, err)
	case tail != "":
		return fmt.Errorf("%s：seed 进程已退出：%s", command, tail)
	default:
		return fmt.Errorf("%s：seed 进程已退出", command)
	}
}

// read 解码子进程输出，分发响应与事件。
func (c *Client) read(r io.Reader) {
	defer close(c.readDone)
	defer c.closeEvents()
	scanner := bufio.NewScanner(r)
	scanner.Buffer(make([]byte, 64<<10), maxLineBytes)
	for scanner.Scan() {
		line := bytes.TrimSpace(scanner.Bytes())
		if len(line) == 0 {
			continue
		}
		rec, err := rpc.DecodeLine(line)
		if err != nil {
			c.queueEvent(domain.NoticeRaised{Text: err.Error(), Error: true})
			continue
		}
		switch rec.Kind {
		case rpc.KindResponse:
			c.deliver(rec.Response)
		case rpc.KindEvent:
			c.queueEvent(rec.Event)
		}
	}
	if err := scanner.Err(); err != nil {
		c.failPending("读取 seed 输出失败：" + err.Error())
		killProcessTree(c.cmd)
	}
}

// failPending 让所有等待中的请求以给定错误结束。
func (c *Client) failPending(message string) {
	c.mu.Lock()
	pending := c.pending
	c.pending = map[string]chan rpc.Response{}
	c.mu.Unlock()
	for _, ch := range pending {
		select {
		case ch <- rpc.Response{Success: false, Error: message}:
		default:
		}
	}
}

// deliver 把响应交给等待中的请求；未知 id 的响应被丢弃。
func (c *Client) deliver(resp *rpc.Response) {
	if resp == nil {
		return
	}
	c.mu.Lock()
	ch := c.pending[resp.ID]
	delete(c.pending, resp.ID)
	c.mu.Unlock()
	if ch == nil {
		return
	}
	select {
	case ch <- *resp:
	default:
	}
}

// queueEvent 把事件放入无界队列，读取协程不再等待界面消费。
func (c *Client) queueEvent(ev domain.Event) {
	c.queueMu.Lock()
	c.queue = append(c.queue, ev)
	c.queueCond.Signal()
	c.queueMu.Unlock()
}

// relay 把队列事件转发到事件通道；队列关闭后排空并关闭通道。
func (c *Client) relay() {
	defer close(c.events)
	for {
		c.queueMu.Lock()
		for len(c.queue) == 0 && !c.queueClosed {
			c.queueCond.Wait()
		}
		if len(c.queue) == 0 && c.queueClosed {
			c.queueMu.Unlock()
			return
		}
		ev := c.queue[0]
		c.queue = c.queue[1:]
		c.queueMu.Unlock()
		select {
		case c.events <- ev:
		case <-c.done:
			return
		}
	}
}

// wait 等待进程退出并收尾；先收完输出，避免 cmd.Wait 关闭管道与读取竞争，
// 再收回 stderr，保证退出错误携带诊断。
func (c *Client) wait() {
	<-c.readDone
	<-c.stderrDone
	err := c.cmd.Wait()
	c.mu.Lock()
	c.exitErr = err
	c.closed = true
	c.pending = map[string]chan rpc.Response{}
	c.mu.Unlock()
	c.doneOnce.Do(func() { close(c.done) })
	c.closeEvents()
}

// drainStderr 收集错误输出尾部，供退出诊断。
func (c *Client) drainStderr(r io.Reader) {
	defer close(c.stderrDone)
	_, _ = io.Copy(c.stderr, r)
}

// closeEvents 保证事件通道只关闭一次。
// closeEvents 标记事件队列关闭并唤醒转发协程。
func (c *Client) closeEvents() {
	c.queueMu.Lock()
	c.queueClosed = true
	c.queueCond.Broadcast()
	c.queueMu.Unlock()
}

// DisplayTitle 返回会话名称或首条消息的单行摘要；都没有时为「未命名会话」。
func (e SessionEntry) DisplayTitle() string {
	if name := strings.TrimSpace(e.Name); name != "" {
		return name
	}
	if strings.TrimSpace(e.FirstMessage) != "(no messages)" {
		if line := firstLine(e.FirstMessage); line != "" {
			return line
		}
	}
	return "未命名会话"
}

// firstUserLine 取首条用户消息的首行作为未命名会话的标题。
func firstUserLine(messages []domain.Message) string {
	for _, message := range messages {
		if message.Role != domain.RoleUser {
			continue
		}
		if line := firstLine(message.Text); line != "" {
			return line
		}
	}
	return ""
}

// firstLine 取文本首个非空行，超长时截断。
func firstLine(text string) string {
	for _, line := range strings.Split(text, "\n") {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		runes := []rune(line)
		if len(runes) > 48 {
			return string(runes[:48]) + "…"
		}
		return line
	}
	return ""
}

// tailBuffer 只保留最近 limit 字节的输出。
type tailBuffer struct {
	mu    sync.Mutex
	limit int
	data  []byte
}

func (b *tailBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.data = append(b.data, p...)
	if len(b.data) > b.limit {
		b.data = append([]byte(nil), b.data[len(b.data)-b.limit:]...)
	}
	return len(p), nil
}

func (b *tailBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return string(b.data)
}
