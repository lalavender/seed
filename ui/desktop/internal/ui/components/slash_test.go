package components

import (
	"slices"
	"testing"

	"seed-desktop/internal/session"
)

func TestSlashMatchesFuzzy(t *testing.T) {
	commands := []session.Command{
		{Name: "review"},
		{Name: "poteto-mode"},
		{Name: "model"},
		{Name: "skill:pote"},
		{Name: "compact"},
	}
	cases := []struct {
		query string
		want  []string
	}{
		{"", []string{"review", "poteto-mode", "model", "skill:pote", "compact"}},
		{"mode", []string{"model", "poteto-mode"}},
		{"pot", []string{"poteto-mode", "skill:pote"}},
		{"eto", []string{"poteto-mode"}},
		{"POTETO", []string{"poteto-mode"}},
		{"view", []string{"review"}},
		{"ptm", nil},
		{"zzz", nil},
	}
	for _, tc := range cases {
		got := SlashMatches(commands, tc.query)
		names := make([]string, 0, len(got))
		for _, command := range got {
			names = append(names, command.Name)
		}
		if !slices.Equal(names, tc.want) {
			t.Fatalf("查询 %q 的匹配 = %v，期望 %v", tc.query, names, tc.want)
		}
	}
}

func TestCommandDoc(t *testing.T) {
	cases := []struct {
		name    string
		command session.Command
		want    string
	}{
		{"技能带路径", session.Command{Name: "skill:pdf", Source: "skill", SourcePath: "/tmp/skills/pdf/SKILL.md"}, "/tmp/skills/pdf/SKILL.md"},
		{"技能无路径", session.Command{Name: "skill:pdf", Source: "skill"}, ""},
		{"扩展", session.Command{Name: "review", Source: "extension", SourcePath: "/tmp/extensions/review.py"}, ""},
		{"提示词", session.Command{Name: "summarize", Source: "prompt", SourcePath: "/tmp/prompts/summarize.md"}, ""},
		{"内置", session.Command{Name: "compact", Source: "builtin", SourcePath: "/tmp/commands/compact.md"}, ""},
	}
	for _, tc := range cases {
		if got := CommandDoc(tc.command); got != tc.want {
			t.Fatalf("%s：CommandDoc = %q，期望 %q", tc.name, got, tc.want)
		}
	}
}

func TestCommandTokenOnlyRecognizesKnownNames(t *testing.T) {
	commands := []session.Command{{Name: "poteto-mode"}, {Name: "model"}}
	cases := []struct {
		text       string
		name       string
		end        int
		recognized bool
	}{
		{"/poteto-mode 修一下", "poteto-mode", 12, true},
		{"/poteto-mode", "poteto-mode", 12, true},
		{"/Poteto-Mode 参数", "poteto-mode", 12, true},
		{"/model", "model", 6, true},
		{"/poteto", "", 0, false},
		{"/nope 参数", "", 0, false},
		{"/", "", 0, false},
		{"普通文本", "", 0, false},
		{" /model", "", 0, false},
	}
	for _, tc := range cases {
		command, end, ok := CommandToken(tc.text, commands)
		if command.Name != tc.name || end != tc.end || ok != tc.recognized {
			t.Fatalf("CommandToken(%q) = (%q,%d,%v)，期望 (%q,%d,%v)",
				tc.text, command.Name, end, ok, tc.name, tc.end, tc.recognized)
		}
	}
}

// 技能展开块还原成 /skill:<名字> 加参数；正文里的结束标签字样以最后一处为准。
func TestParseSkillMessage(t *testing.T) {
	block := "<skill name=\"pdf\" location=\"/tmp/skills/pdf/SKILL.md\">\n" +
		"References are relative to /tmp/skills/pdf.\n\n# PDF 技能\n</skill>"
	cases := []struct {
		name string
		text string
		want SkillMessage
		ok   bool
	}{
		{
			"带参数",
			block + "\n\n处理这个文件",
			SkillMessage{Name: "pdf", Path: "/tmp/skills/pdf/SKILL.md", Args: "处理这个文件"},
			true,
		},
		{
			"无参数",
			block,
			SkillMessage{Name: "pdf", Path: "/tmp/skills/pdf/SKILL.md"},
			true,
		},
		{
			"缺 location",
			"<skill name=\"pdf\">\n正文\n</skill>",
			SkillMessage{Name: "pdf"},
			true,
		},
		{
			"正文里含结束标签",
			"<skill name=\"pdf\" location=\"/tmp/SKILL.md\">\n正文提到 </skill> 只是示例\n</skill>\n\n看这个",
			SkillMessage{Name: "pdf", Path: "/tmp/SKILL.md", Args: "看这个"},
			true,
		},
		{
			"name 为空",
			"<skill name=\"\" location=\"/tmp/SKILL.md\">\n正文\n</skill>",
			SkillMessage{},
			false,
		},
		{
			"普通文本",
			"/skill:pdf 处理这个文件",
			SkillMessage{},
			false,
		},
		{
			"缺结束标签",
			"<skill name=\"pdf\" location=\"/tmp/SKILL.md\">\n正文",
			SkillMessage{},
			false,
		},
	}
	for _, tc := range cases {
		got, ok := ParseSkillMessage(tc.text)
		if ok != tc.ok || got != tc.want {
			t.Fatalf("%s：ParseSkillMessage = (%+v,%v)，期望 (%+v,%v)", tc.name, got, ok, tc.want, tc.ok)
		}
	}
}

// 光标在斜杠后、已有内容前时，只把光标前的部分当查询，内容不会被吞掉。
func TestSlashTokenAtCursor(t *testing.T) {
	cases := []struct {
		text   string
		cursor int
		start  int
		end    int
		query  string
		active bool
	}{
		{"/hello", 1, 0, 1, "", true},
		{"/hello", 6, 0, 6, "hello", true},
		{"/hello", 0, 0, 0, "", false},
		{"hello/", 6, 5, 6, "", true},
		{"src/main/", 9, 0, 0, "", false},
		{"http:/", 6, 0, 0, "", false},
		{" /re 参数", 9, 0, 0, "", false},
		{"http://", 7, 0, 0, "", false},
	}
	for _, tc := range cases {
		start, end, query, active := SlashTokenAt(tc.text, tc.cursor)
		if start != tc.start || end != tc.end || query != tc.query || active != tc.active {
			t.Fatalf("SlashTokenAt(%q,%d) = (%d,%d,%q,%v)，期望 (%d,%d,%q,%v)",
				tc.text, tc.cursor, start, end, query, active, tc.start, tc.end, tc.query, tc.active)
		}
	}
}

// 中文内容前的光标偏移按 rune 计算，不能把字节偏移当成 rune 偏移。
func TestSlashTokenAtCursorWithChinese(t *testing.T) {
	text := "你好 /re"
	cursor := len([]rune(text))
	if _, _, query, active := SlashTokenAt(text, cursor); !active || query != "re" {
		t.Fatalf("中文后斜杠 = %q %v", query, active)
	}
	cursor = len([]rune("你好 /"))
	if _, _, query, active := SlashTokenAt(text, cursor); !active || query != "" {
		t.Fatalf("中文后光标在斜杠后 = %q %v", query, active)
	}
}
