package components

import (
	"sort"
	"strings"

	"seed-desktop/internal/session"
)

// SlashToken 返回文本末尾的斜杠命令片段。
// 斜杠通常位于行首或空白之后，且到文本结尾之间不能有空白；文本末尾的普通
// 文本后也允许，便于把已有内容变成命令参数。URL 与路径不会误触发。
func SlashToken(text string) (start, end int, query string, active bool) {
	return SlashTokenAt(text, -1)
}

// SlashTokenAt 返回光标所在斜杠命令片段。cursor 是 rune 偏移，-1 表示文本末尾；
// 只检查光标之前的文本，光标后的内容不会被当作命令名。斜杠通常必须在行首或
// 空白之后；当光标在文本末尾、斜杠前是普通文本且前缀不含 URL/路径字符时也允许，
// 这样“已有内容/”仍能补全命令。
func SlashTokenAt(text string, cursor int) (start, end int, query string, active bool) {
	if cursor < 0 {
		cursor = len([]rune(text))
	}
	byteCursor := runeToByte(text, cursor)
	before := text[:byteCursor]
	index := strings.LastIndexByte(before, '/')
	if index < 0 {
		return 0, 0, "", false
	}
	if index > 0 {
		switch before[index-1] {
		case ' ', '\t', '\n', '\r':
		default:
			if byteCursor != len(text) || strings.ContainsAny(before[:index], ":/\\") {
				return 0, 0, "", false
			}
		}
	}
	tail := before[index:]
	if strings.ContainsAny(tail, " \t\n\r") {
		return 0, 0, "", false
	}
	return index, byteCursor, strings.ToLower(tail[1:]), true
}

// SlashTokenPrepends 报告补全命令时是否应把命令放到文本开头。
// 斜杠前是普通文本时，已有内容会变成命令参数。
func SlashTokenPrepends(text string, start int) bool {
	if start <= 0 {
		return false
	}
	switch text[start-1] {
	case ' ', '\t', '\n', '\r':
		return false
	default:
		return true
	}
}

// SlashQuery 返回文本末尾斜杠命令的查询；语义与 SlashToken 一致。
func SlashQuery(text string) (query string, active bool) {
	_, _, query, active = SlashToken(text)
	return query, active
}

// SlashQueryAt 返回光标所在斜杠命令的查询。
func SlashQueryAt(text string, cursor int) (query string, active bool) {
	_, _, query, active = SlashTokenAt(text, cursor)
	return query, active
}

// runeToByte 把 rune 偏移转换为字节偏移；越界时停在文本末尾。
func runeToByte(text string, offset int) int {
	if offset <= 0 {
		return 0
	}
	count := 0
	for index := range text {
		if count == offset {
			return index
		}
		count++
	}
	return len(text)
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
