package components

import (
	"sort"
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

// 匹配层级：完全一致排在前缀之前，前缀排在包含之前。
const (
	slashRankNone = iota
	slashRankSubstring
	slashRankPrefix
	slashRankExact
)

// slashRank 给命令名与查询打分；空查询匹配全部，保持原顺序。
func slashRank(name, query string) int {
	query = strings.ToLower(query)
	if query == "" {
		return slashRankPrefix
	}
	lower := strings.ToLower(name)
	switch {
	case lower == query:
		return slashRankExact
	case strings.HasPrefix(lower, query):
		return slashRankPrefix
	case strings.Contains(lower, query):
		return slashRankSubstring
	default:
		return slashRankNone
	}
}

// SlashMatches 返回与查询模糊匹配的命令，按完全一致、前缀、包含排序，
// 同一层保持命令原有顺序。空查询返回全部命令。
func SlashMatches(commands []session.Command, query string) []session.Command {
	type match struct {
		command session.Command
		rank    int
	}
	matches := make([]match, 0, len(commands))
	for _, command := range commands {
		if rank := slashRank(command.Name, query); rank != slashRankNone {
			matches = append(matches, match{command: command, rank: rank})
		}
	}
	if query != "" {
		sort.SliceStable(matches, func(i, j int) bool { return matches[i].rank > matches[j].rank })
	}
	sorted := make([]session.Command, 0, len(matches))
	for _, entry := range matches {
		sorted = append(sorted, entry.command)
	}
	return sorted
}

// CommandDoc 返回命令关联的文档路径：技能返回其 SourcePath，其它来源返回空。
func CommandDoc(command session.Command) string {
	if command.Source == "skill" {
		return command.SourcePath
	}
	return ""
}

// SkillMessage 是 seed 把 /skill:<名字> 展开后得到的用户消息。
type SkillMessage struct {
	Name string // 技能名，不含 skill: 前缀
	Path string // SKILL.md 的绝对路径，可能为空
	Args string // 命令名之后的参数，已去掉首尾空白
}

// Command 返回会话页显示的命令文本，不含参数。
func (s SkillMessage) Command() string { return "/skill:" + s.Name }

// ParseSkillMessage 识别展开后的技能用户消息，见 seed 的 _expand_skill_command。
// 形如 <skill name="X" location="P">…</skill> 加参数；不是这种消息时返回 false。
func ParseSkillMessage(text string) (SkillMessage, bool) {
	if !strings.HasPrefix(text, "<skill ") {
		return SkillMessage{}, false
	}
	open := strings.IndexByte(text, '>')
	closeAt := strings.LastIndex(text, "</skill>")
	if open < 0 || closeAt < open {
		return SkillMessage{}, false
	}
	tag := text[:open]
	name := skillAttr(tag, "name")
	if name == "" {
		return SkillMessage{}, false
	}
	return SkillMessage{
		Name: name,
		Path: skillAttr(tag, "location"),
		Args: strings.TrimSpace(text[closeAt+len("</skill>"):]),
	}, true
}

// skillAttr 返回开标签里 key="值" 的值；属性缺失或没有收尾引号时返回空串。
func skillAttr(tag, key string) string {
	prefix := key + `="`
	start := strings.Index(tag, prefix)
	if start < 0 {
		return ""
	}
	value := tag[start+len(prefix):]
	stop := strings.IndexByte(value, '"')
	if stop < 0 {
		return ""
	}
	return value[:stop]
}

// CommandToken 返回文本开头已识别的斜杠命令，以及命令名结束的符文下标。
// 命令名必须与某条命令完全一致（不区分大小写）才算识别，这样拼错时不会假装识别。
func CommandToken(text string, commands []session.Command) (command session.Command, end int, ok bool) {
	if !strings.HasPrefix(text, "/") {
		return session.Command{}, 0, false
	}
	body := text[1:]
	if index := strings.IndexAny(body, " \t\n"); index >= 0 {
		body = body[:index]
	}
	if body == "" {
		return session.Command{}, 0, false
	}
	lower := strings.ToLower(body)
	for _, candidate := range commands {
		if strings.ToLower(candidate.Name) == lower {
			return candidate, 1 + len([]rune(body)), true
		}
	}
	return session.Command{}, 0, false
}
