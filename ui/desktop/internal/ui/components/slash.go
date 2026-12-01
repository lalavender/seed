package components

import (
	"strings"

	"seed-desktop/internal/session"
)

// SlashQuery 返回草稿开头的斜杠命令查询；出现空白后视为参数阶段，不再补全。
func SlashQuery(text string) (query string, active bool) {
	if !strings.HasPrefix(text, "/") || strings.ContainsAny(text, " \n") {
		return "", false
	}
	return strings.ToLower(strings.TrimPrefix(text, "/")), true
}

// SlashMatches 返回名称以 query 开头的命令。
func SlashMatches(commands []session.Command, query string) []session.Command {
	matches := make([]session.Command, 0, len(commands))
	for _, command := range commands {
		if strings.HasPrefix(strings.ToLower(command.Name), query) {
			matches = append(matches, command)
		}
	}
	return matches
}
