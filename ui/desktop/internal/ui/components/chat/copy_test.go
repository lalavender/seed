package chat

import (
	"testing"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
)

func copyTestModel(copied *string) components.Model {
	return components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current: components.SessionView{
			ModelIndex: 0,
			Expanded:   map[string]bool{},
		},
		Actions: components.Actions{
			Copy: func(text string) { *copied = text },
		},
	}
}

func TestUserMessageCopy(t *testing.T) {
	copied := ""
	m := copyTestModel(&copied)
	block := domain.Block{ID: "b1", Kind: domain.BlockUser, Text: "用户消息原文"}
	tt := myui.NewTester(func(c *myui.Context) {
		userMessage(c, m, block)
	}, 800, 300)
	if err := tt.Click("复制消息"); err != nil {
		t.Fatalf("点击复制：%v", err)
	}
	if copied != block.Text {
		t.Fatalf("复制内容 = %q，期望 %q", copied, block.Text)
	}
	copyRect, ok := tt.Find("复制消息")
	if !ok {
		t.Fatal("找不到复制按钮")
	}
	bodyRect, ok := tt.Find(block.Text)
	if !ok {
		t.Fatal("找不到用户消息")
	}
	if copyRect.Y < bodyRect.Y+bodyRect.H {
		t.Fatalf("复制按钮应在消息下方：copy=%+v body=%+v", copyRect, bodyRect)
	}
	if copyRect.X > bodyRect.X+20 {
		t.Fatalf("复制按钮应对齐消息左侧：copy=%+v body=%+v", copyRect, bodyRect)
	}
}

func TestAssistantMessageCopy(t *testing.T) {
	copied := ""
	copiedID := ""
	m := copyTestModel(&copied)
	m.Actions.CopyReply = func(id string) { copiedID = id }
	block := domain.Block{ID: "b1", Kind: domain.BlockAssistant, Text: "回答内容"}
	tt := myui.NewTester(func(c *myui.Context) {
		assistantMessage(c, m, block)
	}, 800, 300)
	if err := tt.Click("复制回答"); err != nil {
		t.Fatalf("点击复制：%v", err)
	}
	if copiedID != block.ID {
		t.Fatalf("复制块 = %q，期望 %q", copiedID, block.ID)
	}
	copyRect, ok := tt.Find("复制回答")
	if !ok {
		t.Fatal("找不到复制按钮")
	}
	bodyRect, ok := tt.Find(block.Text)
	if !ok {
		t.Fatal("找不到回答正文")
	}
	if copyRect.Y < bodyRect.Y+bodyRect.H {
		t.Fatalf("复制按钮应在回答下方：copy=%+v body=%+v", copyRect, bodyRect)
	}
	if copyRect.X > bodyRect.X+20 {
		t.Fatalf("复制按钮应对齐回答左侧：copy=%+v body=%+v", copyRect, bodyRect)
	}
}

func TestThinkingHasNoCopy(t *testing.T) {
	copied := ""
	m := copyTestModel(&copied)
	block := domain.Block{ID: "b1", Kind: domain.BlockThinking, Text: "思考内容"}
	tt := myui.NewTester(func(c *myui.Context) {
		thinkingBlock(c, m, block)
	}, 800, 300)
	if tt.HasText("复制思考") {
		t.Fatalf("思考过程不应有复制按钮：%v", tt.Texts())
	}
}

func TestAssistantMessageBranch(t *testing.T) {
	copied := ""
	forkedID := ""
	m := copyTestModel(&copied)
	m.Actions.ForkReply = func(id string) { forkedID = id }
	block := domain.Block{ID: "b1", Kind: domain.BlockAssistant, Text: "回答内容"}
	tt := myui.NewTester(func(c *myui.Context) {
		assistantMessage(c, m, block)
	}, 800, 300)
	branchRect, ok := tt.Find("分叉会话")
	if !ok {
		t.Fatal("找不到分叉按钮")
	}
	copyRect, ok := tt.Find("复制回答")
	if !ok {
		t.Fatal("找不到复制按钮")
	}
	if branchRect.X <= copyRect.X || branchRect.Y != copyRect.Y {
		t.Fatalf("分叉按钮应在复制按钮右侧：copy=%+v branch=%+v", copyRect, branchRect)
	}
	if err := tt.Click("分叉会话"); err != nil {
		t.Fatalf("点击分叉：%v", err)
	}
	if forkedID != block.ID {
		t.Fatalf("分叉块 = %q，期望 %q", forkedID, block.ID)
	}
}
