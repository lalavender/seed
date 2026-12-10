// Package session 定义桌面端与 seed 进程之间的会话客户端边界。
// 界面层只依赖本包的 Client 与 Snapshot，不接触线路格式。
package session

import (
	"context"
	"time"

	"seed-desktop/internal/domain"
)

// Image 是一张待发送的图片；Data 是原始图片字节。
type Image struct {
	Data     []byte
	MimeType string
}

// Prompt 是一条待发送的用户消息。
type Prompt struct {
	Text   string
	Images []Image
}

// Meta 是快照里的会话元信息。
type Meta struct {
	SessionID     string
	SessionPath   string
	Title         string
	Workspace     string
	Provider      string
	Model         string
	ModelName     string
	ThinkingLevel string
}

// ThinkingLevels 是 seed 支持的思考强度档位。
var ThinkingLevels = []string{"off", "minimal", "low", "medium", "high", "xhigh", "max"}

// Model 是可切换的会话模型。
type Model struct {
	Provider string
	ID       string
	Name     string
}

// ModelInfo 是模型目录里的一个聊天模型。
type ModelInfo struct {
	Provider      string
	ProviderName  string
	ID            string
	Name          string
	API           string
	BuiltIn       bool
	Configured    bool
	Reasoning     bool
	Input         []string
	ContextWindow int
	MaxTokens     int
}

// ProviderInfo 是模型目录里的一个供应商。
type ProviderInfo struct {
	ID         string
	Name       string
	BuiltIn    bool
	Configured bool
	Source     string
	Label      string
}

// CustomModelInfo 是自定义供应商下的一个模型。
type CustomModelInfo struct {
	ID            string
	Name          string
	ContextWindow int
	MaxTokens     int
	Reasoning     bool
	Input         []string
}

// CustomProviderInfo 是用户自定义的第三方供应商。
type CustomProviderInfo struct {
	ID        string
	Name      string
	BaseURL   string
	API       string
	BuiltIn   bool
	HasAPIKey bool
	Models    []CustomModelInfo
}

// ModelCatalog 是模型设置页的完整目录。
type ModelCatalog struct {
	Models    []ModelInfo
	Providers []ProviderInfo
	Custom    []CustomProviderInfo
	Error     string
}

// CustomProviderInput 是保存自定义模型时的供应商与模型信息。
type CustomProviderInput struct {
	ID      string
	Name    string
	BaseURL string
	API     string
	APIKey  string
	Models  []CustomModelInfo
}

// ModelTestResult 是测试模型连接的结果。
type ModelTestResult struct {
	OK        bool
	Message   string
	Error     string
	Text      string
	LatencyMS int64
}

// Command 是可通过提示词触发的斜杠命令。
type Command struct {
	Name        string
	Description string
	Source      string
	// SourcePath 是命令定义来源文件路径，技能为 SKILL.md；服务端未提供时为空。
	SourcePath string
}

// PluginKind 是可管理资源的类别。
type PluginKind string

const (
	PluginKindSkill     PluginKind = "skill"
	PluginKindExtension PluginKind = "extension"
)

const (
	PluginScopeGlobal  = "global"
	PluginScopeProject = "project"
)

// PluginSkill 是插件页里的一个技能。
type PluginSkill struct {
	Name        string
	Description string
	Path        string
	Scope       string
	Source      string
	Enabled     bool
	Removable   bool
}

// PluginExtension 是插件页里的一个扩展。
type PluginExtension struct {
	Name      string
	Path      string
	Scope     string
	Source    string
	Enabled   bool
	Removable bool
}

// PluginList 是一次插件清单查询的结果。
type PluginList struct {
	Skills     []PluginSkill
	Extensions []PluginExtension
}

// Launch 是新建会话进程的启动偏好。
type Launch struct {
	Provider string
	Model    string
	// Ephemeral 表示只读取工作区资源，不创建或写入会话文件。
	Ephemeral bool
}

// Snapshot 是附着会话时返回的初始视图：元信息、可用模型与历史消息。
type Snapshot struct {
	Meta     Meta
	Models   []Model
	Messages []domain.Message
}

// ContextUsage 是当前上下文占用；Tokens 或 Percent 为 nil 表示压缩后
// 还没有可靠用量，直到下一条助手回复。Window 为零表示未知。
type ContextUsage struct {
	Tokens  *int
	Percent *float64
	Window  int
}

// ForkMessage 是可供分叉的用户消息。
type ForkMessage struct {
	EntryID string
	Text    string
}

// Entry 是会话元数据。ParentSessionKind 是父会话关系种类的自由字符串：
// 空表示用户可见分支（fork 与旧数据），非空表示内部子会话。
// 客户端不解释具体取值，只按空/非空区分。
type Entry struct {
	ID                string
	Path              string
	Title             string
	ParentSessionPath string
	ParentSessionKind string
	// Status 是会话状态，由最后一条 assistant 的停止原因推断。
	Status string
	// ModelProvider/ModelID 是会话最后使用的模型；缺失时为空。
	ModelProvider string
	ModelID       string
	Modified      time.Time
}

// Catalog 列出一个工作区的历史会话，按最近修改降序。
type Catalog func(ctx context.Context, workspace string) ([]Entry, error)

// Client 是一个会话连接。实现可以是 RPC 子进程，也可以是 fixture 回放的 fake。
type Client interface {
	// Attach 附着会话并返回初始快照。
	Attach(ctx context.Context) (Snapshot, error)
	// Prompt 发送一条用户消息；事件通过 Events 返回。
	Prompt(ctx context.Context, p Prompt) error
	// Steer 生成中发送一条 steering 消息：当前回合结束后、下次模型请求前投递。
	Steer(ctx context.Context, p Prompt) error
	// Abort 中止当前生成。
	Abort(ctx context.Context) error
	// SetModel 切换模型。
	SetModel(ctx context.Context, provider, modelID string) error
	// SetThinking 设置思考强度。
	SetThinking(ctx context.Context, level string) error
	// Commands 返回当前会话可用的斜杠命令。
	Commands(ctx context.Context) ([]Command, error)
	// Plugins 列出技能与扩展。
	Plugins(ctx context.Context) (PluginList, error)
	// SetPluginEnabled 启用或禁用技能/扩展并返回刷新后的清单。
	SetPluginEnabled(ctx context.Context, kind PluginKind, path string, enabled bool) (PluginList, error)
	// DeletePlugin 删除技能/扩展并返回刷新后的清单。
	DeletePlugin(ctx context.Context, kind PluginKind, path string) (PluginList, error)
	// AddSkill 把来源复制到全局或项目的技能目录，并返回刷新后的清单。
	AddSkill(ctx context.Context, scope, sourcePath string) (PluginList, error)
	// GetModelCatalog 返回内置与自定义模型目录。
	GetModelCatalog(ctx context.Context) (ModelCatalog, error)
	// SaveCustomModel 新增或更新一个自定义供应商下的模型，并返回最新目录。
	SaveCustomModel(ctx context.Context, provider CustomProviderInput) (ModelCatalog, error)
	// DeleteCustomProvider 删除自定义供应商并返回最新目录。
	DeleteCustomProvider(ctx context.Context, providerID string) (ModelCatalog, error)
	// TestModel 测试已保存模型的连接。
	TestModel(ctx context.Context, provider, modelID string) (ModelTestResult, error)
	// Rename 设置会话名称。
	Rename(ctx context.Context, name string) error
	// ListSessions 返回当前会话目录下的会话元数据，含父会话关系、状态与模型。
	ListSessions(ctx context.Context) ([]Entry, error)
	// SessionMessages 读取另一个会话（如历史子会话）的消息；sessionPath 是它的会话文件。
	SessionMessages(ctx context.Context, sessionPath string) ([]domain.Message, error)
	// Stats 返回当前上下文用量。
	Stats(ctx context.Context) (ContextUsage, error)
	// Compact 手动压缩当前会话上下文；instructions 可为空。
	Compact(ctx context.Context, instructions string) error
	// ForkMessages 返回可供分叉的用户消息。
	ForkMessages(ctx context.Context) ([]ForkMessage, error)
	// Fork 在指定用户消息之前创建新分支。
	Fork(ctx context.Context, entryID string) error
	// Clone 在当前叶节点创建新分支。
	Clone(ctx context.Context) error
	// Events 返回规范化事件流；关闭客户端后通道关闭。
	Events() <-chan domain.Event
	// Close 释放连接与事件通道。
	Close() error
}
