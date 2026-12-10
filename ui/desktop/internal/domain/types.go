// Package domain 定义桌面端会话的有序块、工具状态与规范化事件。
// 该包不理解线路格式（JSONL），只处理 internal/rpc 归一化后的事件。
package domain

// Role 是历史消息的发送方。
type Role string

const (
	RoleUser       Role = "user"
	RoleAssistant  Role = "assistant"
	RoleToolResult Role = "toolResult"
)

// ToolCall 是一条助手消息里的工具调用；Arguments 已由解码器格式化为单行摘要。
type ToolCall struct {
	ID        string
	Name      string
	Arguments string
}

// Image 是消息里的一张图片；Data 是原始图片字节，Key 是渲染缓存的稳定键。
type Image struct {
	MimeType string
	Data     []byte
	Key      string
}

// Message 是快照与事件中的一条历史消息。
type Message struct {
	Role         Role
	Text         string
	Images       []Image
	Thinking     string
	ToolCalls    []ToolCall
	ToolCallID   string
	ToolName     string
	ToolDiff     string
	IsError      bool
	StopReason   string
	ErrorMessage string
	Timestamp    int64
	DurationMs   int64
}

// BlockKind 区分转录中的块类型。
type BlockKind string

const (
	BlockUser      BlockKind = "user"
	BlockAssistant BlockKind = "assistant"
	BlockThinking  BlockKind = "thinking"
	BlockTool      BlockKind = "tool"
	BlockNotice    BlockKind = "notice"
	BlockError     BlockKind = "error"
)

// ToolState 是工具卡片的生命周期状态。
type ToolState string

const (
	ToolRunning   ToolState = "running"
	ToolCompleted ToolState = "completed"
	ToolFailed    ToolState = "failed"
	ToolCancelled ToolState = "cancelled"
)

// StreamState 是当前会话的流式状态。
type StreamState string

const (
	StreamIdle      StreamState = "idle"
	StreamStreaming StreamState = "streaming"
	StreamAborted   StreamState = "aborted"
	StreamError     StreamState = "error"
)

// Block 是转录中的一个有序块；ID 由 reducer 分配，供列表键使用。
type Block struct {
	ID         string
	Kind       BlockKind
	Text       string
	Images     []Image
	ToolName   string
	ToolCallID string
	ToolArgs   string
	ToolOutput string
	ToolDiff   string
	Tool       ToolState
	Streaming  bool
}

// SubagentStatus 是子agent 的运行状态；取值与扩展通道的 status 字段一致。
type SubagentStatus string

const (
	SubagentRunning   SubagentStatus = "running"
	SubagentCompleted SubagentStatus = "completed"
	SubagentFailed    SubagentStatus = "failed"
)

// SubagentModel 是子会话使用的模型；Name 只有 live 事件会带，历史列表只给 provider 与 id。
type SubagentModel struct {
	Provider string
	ID       string
	Name     string
}

// SubagentState 是一个子agent：元数据加上它自己的会话状态。
// 子会话与主会话完全同构，因此 State 直接复用同一套 Reduce/Restore 与转录渲染。
type SubagentState struct {
	ID            string
	Description   string
	Status        SubagentStatus
	SessionPath   string
	Error         string
	ModelProvider string
	ModelID       string
	ModelName     string
	State         SessionState
}

// SubagentInfo 是历史子会话列表中的一项元数据；Name 是会话名，即任务描述。
type SubagentInfo struct {
	ID            string
	SessionPath   string
	Name          string
	Status        SubagentStatus
	ModelProvider string
	ModelID       string
	ModelName     string
}

// UIRequest 是尚未响应的扩展 UI 请求；当前切片只展示，不发送响应。
type UIRequest struct {
	ID      string
	Method  string
	Title   string
	Message string
	Options []string
}

// RetryState 是自动重试的当前进度。
type RetryState struct {
	Attempt      int
	MaxAttempts  int
	DelayMs      int
	ErrorMessage string
}

// SessionState 是一个会话的可渲染状态；由 Reduce 从空状态或快照历史构建。
type SessionState struct {
	Title         string
	Blocks        []Block
	Stream        StreamState
	ThinkingLevel string
	Steering      int
	FollowUp      int
	Compacting    bool
	Retry         *RetryState
	PendingUI     *UIRequest
	// ExtensionStatus 是扩展通过 setStatus 上报的状态文本，按状态键索引。
	ExtensionStatus map[string]string
	// Notifications 是尚未呈现的扩展 notify 通知；界面取出后清空。
	Notifications []ExtensionNotice
	// Subagents 是当前会话的子agent；并行时有多项，按首次出现的顺序排列。
	Subagents []SubagentState
	// nextID 为块 ID 计数器；随状态传递，保证流式过程中 ID 不再分配给已删除的块。
	nextID int
}

// Busy 报告当前是否处于生成中。
func (s SessionState) Busy() bool {
	return s.Stream == StreamStreaming
}

// AssistantUpdate 是 message_update 内部 assistantMessageEvent 的归一化形式。
type AssistantUpdate struct {
	Kind         UpdateKind
	ContentIndex int
	Delta        string
	Content      string
	Reason       string
	ToolCall     *ToolCall
}

// UpdateKind 是助手流式增量的种类。
type UpdateKind string

const (
	UpdateStart         UpdateKind = "start"
	UpdateTextStart     UpdateKind = "text_start"
	UpdateTextDelta     UpdateKind = "text_delta"
	UpdateTextEnd       UpdateKind = "text_end"
	UpdateThinkingStart UpdateKind = "thinking_start"
	UpdateThinkingDelta UpdateKind = "thinking_delta"
	UpdateThinkingEnd   UpdateKind = "thinking_end"
	UpdateToolCallStart UpdateKind = "tool_call_start"
	UpdateToolCallDelta UpdateKind = "tool_call_delta"
	UpdateToolCallEnd   UpdateKind = "tool_call_end"
	UpdateDone          UpdateKind = "done"
	UpdateError         UpdateKind = "error"
)

// Event 是 reducer 消费的规范化事件；具体类型见本文件后半部分。
type Event interface {
	event()
}

// AgentStarted 表示一次 agent 运行开始。
type AgentStarted struct{}

func (AgentStarted) event() {}

// AgentEnded 表示一次 agent 运行结束；WillRetry 为真时后续还有自动重试。
type AgentEnded struct {
	Messages  []Message
	WillRetry bool
}

func (AgentEnded) event() {}

// TurnStarted 表示一个回合开始。
type TurnStarted struct{}

func (TurnStarted) event() {}

// TurnEnded 表示一个回合结束。
type TurnEnded struct {
	Message     Message
	ToolResults []Message
}

func (TurnEnded) event() {}

// MessageStarted 表示一条消息开始。
type MessageStarted struct {
	Message Message
}

func (MessageStarted) event() {}

// MessageUpdated 表示一条助手消息的流式增量。
type MessageUpdated struct {
	Message Message
	Update  AssistantUpdate
}

func (MessageUpdated) event() {}

// MessageEnded 表示一条消息结束。
type MessageEnded struct {
	Message Message
}

func (MessageEnded) event() {}

// ToolExecutionStarted 表示工具开始执行。
type ToolExecutionStarted struct {
	ToolCallID string
	ToolName   string
	Args       string
}

func (ToolExecutionStarted) event() {}

// ToolExecutionUpdated 表示工具的部分输出。
type ToolExecutionUpdated struct {
	ToolCallID string
	ToolName   string
	Output     string
	Diff       string
}

func (ToolExecutionUpdated) event() {}

// ToolExecutionEnded 表示工具执行结束。
type ToolExecutionEnded struct {
	ToolCallID string
	ToolName   string
	Output     string
	Diff       string
	IsError    bool
}

func (ToolExecutionEnded) event() {}

// QueueUpdated 表示排队消息数量变化；内容为排队消息文本。
type QueueUpdated struct {
	Steering []string
	FollowUp []string
}

func (QueueUpdated) event() {}

// CompactionStarted 表示上下文压缩开始。
type CompactionStarted struct {
	Reason string
}

func (CompactionStarted) event() {}

// CompactionEnded 表示上下文压缩结束。
type CompactionEnded struct {
	Reason       string
	Aborted      bool
	WillRetry    bool
	ErrorMessage string
}

func (CompactionEnded) event() {}

// AutoRetryStarted 表示一次自动重试开始。
type AutoRetryStarted struct {
	Attempt      int
	MaxAttempts  int
	DelayMs      int
	ErrorMessage string
}

func (AutoRetryStarted) event() {}

// AutoRetryEnded 表示自动重试序列结束。
type AutoRetryEnded struct {
	Success    bool
	Attempt    int
	FinalError string
}

func (AutoRetryEnded) event() {}

// SessionRenamed 表示会话名称变化；Name 为空表示恢复为未命名。
type SessionRenamed struct {
	Name string
}

func (SessionRenamed) event() {}

// ThinkingLevelChanged 表示思考档位变化。
type ThinkingLevelChanged struct {
	Level string
}

func (ThinkingLevelChanged) event() {}

// ExtensionUIRequested 表示扩展发起的 UI 请求；setStatus 携带状态键与文本
// （文本为 nil 表示清除该键）。
type ExtensionUIRequested struct {
	ID         string
	Method     string
	Title      string
	Message    string
	Options    []string
	StatusKey  string
	StatusText *string
	NotifyType string
}

// ExtensionNotice 是扩展 notify 产生的一条桌面端通知。
type ExtensionNotice struct {
	Text string
	Type string
}

func (ExtensionUIRequested) event() {}

// ExtensionFailed 表示扩展处理事件失败。
type ExtensionFailed struct {
	ExtensionPath string
	Error         string
}

func (ExtensionFailed) event() {}

// SubagentEvent 是扩展转发的子agent 事件：元数据加上子会话内部的会话事件。
// Event 为 nil 时只更新元数据（开始事件与结束事件不带内部事件）；
// Model 为 nil 表示事件没有携带模型，已有模型信息保持不变。
type SubagentEvent struct {
	ID          string
	Description string
	Status      SubagentStatus
	SessionPath string
	Error       string
	Model       *SubagentModel
	Event       Event
}

func (SubagentEvent) event() {}

// SubagentsDiscovered 是父会话的历史子agent 列表；只补缺失的 ID，不覆盖 live 状态。
type SubagentsDiscovered struct {
	Items []SubagentInfo
}

func (SubagentsDiscovered) event() {}

// SubagentHistoryLoaded 用历史消息还原某个子agent 的转录。
type SubagentHistoryLoaded struct {
	ID       string
	Messages []Message
}

func (SubagentHistoryLoaded) event() {}

// SubagentHistoryFailed 记录某个历史子agent 加载失败的原因。
type SubagentHistoryFailed struct {
	ID    string
	Error string
}

func (SubagentHistoryFailed) event() {}

// Interrupted 是本地控制事件：用户中止，不是线路记录。
type Interrupted struct{}

func (Interrupted) event() {}

// NoticeRaised 是本地控制事件：界面层的提示或错误，不是线路记录。
type NoticeRaised struct {
	Text  string
	Error bool
}

func (NoticeRaised) event() {}
