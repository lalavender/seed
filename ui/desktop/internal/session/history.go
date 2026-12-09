package session

import (
	"bufio"
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"strings"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/rpc"
)

// maxSessionLineBytes 是单行会话记录的读取上限；工具输出可能很大，远高于普通消息。
const maxSessionLineBytes = 64 << 20

// History 是从会话文件直接还原的只读视图，用于在没有 RPC 进程时渲染会话。
type History struct {
	Messages      []domain.Message
	Title         string
	ThinkingLevel string
	Model         *Model
}

// historyEntry 是 JSONL 会话文件里一行条目中桌面端需要的字段。
type historyEntry struct {
	Type             string          `json:"type"`
	ID               string          `json:"id"`
	ParentID         string          `json:"parentId"`
	Message          json.RawMessage `json:"message"`
	Name             string          `json:"name"`
	ThinkingLevel    string          `json:"thinkingLevel"`
	Provider         string          `json:"provider"`
	ModelID          string          `json:"modelId"`
	FirstKeptEntryID string          `json:"firstKeptEntryId"`
}

// ReadHistory 读取会话文件，按叶节点路径还原可显示的消息与元信息。
// 压缩边界与 seed 的 build_session_context 一致：只保留 firstKeptEntryId 起的消息。
func ReadHistory(path string) (History, error) {
	file, err := os.Open(path)
	if err != nil {
		return History{}, fmt.Errorf("打开会话文件：%w", err)
	}
	defer func() { _ = file.Close() }()

	scanner := bufio.NewScanner(file)
	scanner.Buffer(make([]byte, 0, 64<<10), maxSessionLineBytes)
	byID := map[string]historyEntry{}
	headerSeen := false
	leafID := ""
	title := ""
	for scanner.Scan() {
		line := bytes.TrimSpace(scanner.Bytes())
		if len(line) == 0 {
			continue
		}
		if !headerSeen {
			var header struct {
				Type string `json:"type"`
				ID   string `json:"id"`
			}
			if json.Unmarshal(line, &header) != nil || header.Type != "session" || header.ID == "" {
				return History{}, fmt.Errorf("会话文件缺少会话头：%s", path)
			}
			headerSeen = true
			continue
		}
		var entry historyEntry
		if json.Unmarshal(line, &entry) != nil || entry.ID == "" || entry.Type == "" {
			continue
		}
		byID[entry.ID] = entry
		leafID = entry.ID
		if entry.Type == "session_info" {
			title = cleanHistoryTitle(entry.Name)
		}
	}
	if err := scanner.Err(); err != nil {
		return History{}, fmt.Errorf("读取会话文件：%w", err)
	}
	if !headerSeen {
		return History{}, fmt.Errorf("会话文件为空：%s", path)
	}

	pathEntries := leafPath(byID, leafID)
	history := History{Title: title}
	var model *Model
	for _, entry := range pathEntries {
		switch entry.Type {
		case "thinking_level_change":
			if entry.ThinkingLevel != "" {
				history.ThinkingLevel = entry.ThinkingLevel
			}
		case "model_change":
			if entry.Provider != "" && entry.ModelID != "" {
				model = &Model{Provider: entry.Provider, ID: entry.ModelID}
			}
		case "message":
			var meta struct {
				Provider string `json:"provider"`
				Model    string `json:"model"`
			}
			if json.Unmarshal(entry.Message, &meta) == nil && meta.Provider != "" && meta.Model != "" {
				model = &Model{Provider: meta.Provider, ID: meta.Model}
			}
		}
	}
	history.Model = model
	history.Messages = historyMessages(pathEntries)
	return history, nil
}

// leafPath 从最后一条条目沿 parentId 回溯到根，返回根到叶的顺序。
func leafPath(byID map[string]historyEntry, leafID string) []historyEntry {
	path := make([]historyEntry, 0, len(byID))
	visited := map[string]bool{}
	for current := leafID; current != ""; {
		entry, ok := byID[current]
		if !ok || visited[current] {
			break
		}
		visited[current] = true
		path = append(path, entry)
		current = entry.ParentID
	}
	for i, j := 0, len(path)-1; i < j; i, j = i+1, j-1 {
		path[i], path[j] = path[j], path[i]
	}
	return path
}

// historyMessages 按压缩边界挑出消息条目；界面不显示压缩摘要本身。
func historyMessages(path []historyEntry) []domain.Message {
	compactionIndex := -1
	firstKept := ""
	for i, entry := range path {
		if entry.Type == "compaction" && entry.FirstKeptEntryID != "" {
			compactionIndex = i
			firstKept = entry.FirstKeptEntryID
		}
	}
	messages := make([]domain.Message, 0, len(path))
	appendEntry := func(entry historyEntry) {
		if entry.Type != "message" || len(entry.Message) == 0 {
			return
		}
		message, err := rpc.DecodeMessage(entry.Message)
		if err != nil {
			return
		}
		messages = append(messages, message)
	}
	if compactionIndex < 0 {
		for _, entry := range path {
			appendEntry(entry)
		}
		return messages
	}
	foundFirstKept := false
	for i := 0; i < compactionIndex; i++ {
		if path[i].ID == firstKept {
			foundFirstKept = true
		}
		if foundFirstKept {
			appendEntry(path[i])
		}
	}
	for i := compactionIndex + 1; i < len(path); i++ {
		appendEntry(path[i])
	}
	return messages
}

// cleanHistoryTitle 清洗会话名：换行换成空格并去掉首尾空白。
func cleanHistoryTitle(name string) string {
	name = strings.ReplaceAll(name, "\r", " ")
	name = strings.ReplaceAll(name, "\n", " ")
	return strings.TrimSpace(name)
}
