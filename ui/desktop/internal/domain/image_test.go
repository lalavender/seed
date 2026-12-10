package domain

import "testing"

func testDomainImage(key string) Image {
	return Image{MimeType: "image/png", Data: []byte("image"), Key: key}
}

func TestRestoreKeepsImages(t *testing.T) {
	state := Restore([]Message{
		{Role: RoleUser, Text: "看图", Images: []Image{testDomainImage("u1")}},
		{Role: RoleAssistant, Text: "收到", Images: []Image{testDomainImage("a1")}},
	})
	if len(state.Blocks) != 2 {
		t.Fatalf("块数量 = %d，期望 2", len(state.Blocks))
	}
	if len(state.Blocks[0].Images) != 1 || state.Blocks[0].Images[0].Key != "u1" {
		t.Fatalf("用户图片丢失：%+v", state.Blocks[0])
	}
	if len(state.Blocks[1].Images) != 1 || state.Blocks[1].Images[0].Key != "a1" {
		t.Fatalf("助手图片丢失：%+v", state.Blocks[1])
	}
}

func TestStreamingAssistantKeepsImages(t *testing.T) {
	state := SessionState{}
	state = Reduce(state, MessageStarted{Message: Message{
		Role: RoleAssistant, Text: "生成中", Images: []Image{testDomainImage("stream")},
	}})
	state = Reduce(state, MessageEnded{Message: Message{
		Role: RoleAssistant, Text: "完成", Images: []Image{testDomainImage("stream")}, StopReason: "stop",
	}})
	if len(state.Blocks) != 1 || len(state.Blocks[0].Images) != 1 {
		t.Fatalf("流式助手图片丢失：%+v", state.Blocks)
	}
	if state.Blocks[0].Streaming {
		t.Fatal("消息结束后不应仍在流式")
	}
}
