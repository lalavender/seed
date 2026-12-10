package ui

import (
	"context"
	"fmt"
	"strings"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/session"
)

// builtinCommands 只收录桌面端界面没有直接入口的斜杠命令。
// settings/new/model/name/export/copy/quit 已有按钮或菜单，不再重复提供。
var builtinCommands = []session.Command{
	{Name: "compact", Description: "压缩上下文，可带说明", Source: "builtin"},
	{Name: "session", Description: "显示会话信息与上下文用量", Source: "builtin"},
}

// desktopCommands 返回内置命令的副本，避免后续 append 修改全局切片。
func desktopCommands() []session.Command {
	return append([]session.Command(nil), builtinCommands...)
}

// mergeCommands 把服务端命令接在内置命令之后；同名服务端命令被忽略，
// 与 seed 交互模式中内置命令优先的行为一致。
func mergeCommands(server []session.Command) []session.Command {
	commands := desktopCommands()
	seen := make(map[string]bool, len(commands)+len(server))
	for _, command := range commands {
		seen[command.Name] = true
	}
	for _, command := range server {
		if command.Name == "" || seen[command.Name] {
			continue
		}
		seen[command.Name] = true
		commands = append(commands, command)
	}
	return commands
}

// extensionCommand 报告文本是否为纯扩展命令：这类命令由 seed 扩展直接处理，
// 不启动模型回合。空闲时立即发送，生成中与普通消息一样进入本地队列。
func extensionCommand(c *chat, text string) bool {
	name, _ := splitSlashCommand(text)
	if name == "" {
		return false
	}
	name = strings.ToLower(name)
	for _, command := range c.commands {
		if strings.ToLower(command.Name) == name {
			return command.Source == "extension"
		}
	}
	return false
}

// runBuiltinCommand 执行桌面端斜杠命令；非本地命令返回 false，继续交给 seed。
func (a *app) runBuiltinCommand(c *chat, text string) bool {
	name, args := splitSlashCommand(text)
	switch name {
	case "compact":
		a.commandCompact(c, args)
	case "session":
		a.commandSession(c)
	default:
		return false
	}
	return true
}

// splitSlashCommand 拆分命令名与参数；不是斜杠命令时返回空名。
func splitSlashCommand(text string) (name, args string) {
	text = strings.TrimSpace(text)
	if !strings.HasPrefix(text, "/") {
		return "", ""
	}
	body := strings.TrimPrefix(text, "/")
	if index := strings.IndexAny(body, " \t\n"); index >= 0 {
		return body[:index], strings.TrimSpace(body[index+1:])
	}
	return body, ""
}

// notice 在转录中追加一条非错误提示。
func (a *app) notice(c *chat, text string) {
	c.state = domain.Reduce(c.state, domain.NoticeRaised{Text: text})
	a.refresh()
}

// commandCompact 请求 seed 手动压缩上下文；压缩进度与结果通过事件流显示。
func (a *app) commandCompact(c *chat, instructions string) {
	client := c.client
	if client == nil {
		c.pendingCompact = &instructions
		a.ensure(c)
		return
	}
	a.compactWith(c, client, instructions)
}

// compactWith 向已连接的客户端发起压缩。
func (a *app) compactWith(c *chat, client session.Client, instructions string) {
	go func() {
		if err := client.Compact(context.Background(), instructions); err != nil {
			a.update(func() {
				a.fail(c, fmt.Errorf("压缩上下文：%w", err))
			})
		}
	}()
}

// commandSession 把当前会话信息写入转录。
func (a *app) commandSession(c *chat) {
	model := "未选择"
	if current, ok := a.currentModel(c); ok {
		model = modelName(current)
	}
	level := c.state.ThinkingLevel
	if level == "" {
		level = "off"
	}
	users, assistants, tools := 0, 0, 0
	for _, block := range c.state.Blocks {
		switch block.Kind {
		case domain.BlockUser:
			users++
		case domain.BlockAssistant:
			assistants++
		case domain.BlockTool:
			tools++
		}
	}
	path := c.sessionPath
	if path == "" {
		path = "尚未保存"
	}
	lines := []string{
		"会话：" + c.displayTitle(),
		"工作区：" + c.workspace,
		"模型：" + model + " · 思考：" + level,
		fmt.Sprintf("消息：用户 %d · 助手 %d · 工具 %d", users, assistants, tools),
		"文件：" + path,
	}
	if c.usage.Window > 0 {
		if c.usage.Percent != nil {
			lines = append(lines, fmt.Sprintf("上下文：%.0f%% / %d", *c.usage.Percent, c.usage.Window))
		} else {
			lines = append(lines, fmt.Sprintf("上下文：? / %d", c.usage.Window))
		}
	}
	a.notice(c, strings.Join(lines, "\n"))
}
