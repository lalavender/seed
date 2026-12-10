package rpc

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"image"
	"image/color"
	"image/png"
	"testing"
)

// testImagePNG 返回一张可解码的红色 PNG，供图片内容块测试使用。
func testImagePNG(t *testing.T) []byte {
	t.Helper()
	img := image.NewRGBA(image.Rect(0, 0, 4, 4))
	for y := 0; y < 4; y++ {
		for x := 0; x < 4; x++ {
			img.Set(x, y, color.RGBA{R: 240, G: 30, B: 30, A: 255})
		}
	}
	var buf bytes.Buffer
	if err := png.Encode(&buf, img); err != nil {
		t.Fatalf("编码测试图片：%v", err)
	}
	return buf.Bytes()
}

func TestDecodeImageContent(t *testing.T) {
	data := base64.StdEncoding.EncodeToString(testImagePNG(t))
	payload, err := json.Marshal(map[string]any{
		"messages": []any{map[string]any{
			"role": "user",
			"content": []any{
				map[string]any{"type": "text", "text": "看看这张图"},
				map[string]any{"type": "image", "data": data, "mimeType": "image/png"},
			},
		}},
	})
	if err != nil {
		t.Fatal(err)
	}
	messages, err := DecodeMessages(payload)
	if err != nil {
		t.Fatalf("解码图片消息：%v", err)
	}
	if len(messages) != 1 || len(messages[0].Images) != 1 {
		t.Fatalf("图片未进入领域消息：%+v", messages)
	}
	image := messages[0].Images[0]
	if image.MimeType != "image/png" || len(image.Data) == 0 || image.Key == "" {
		t.Fatalf("图片字段不完整：%+v", image)
	}
	if messages[0].Text != "看看这张图" {
		t.Fatalf("文本不应包含图片占位：%q", messages[0].Text)
	}
}

func TestDecodeInvalidImageFallsBackToPlaceholder(t *testing.T) {
	payload := json.RawMessage(`{"messages":[{"role":"user","content":[{"type":"image","data":"not-base64","mimeType":"image/png"}]}]}`)
	messages, err := DecodeMessages(payload)
	if err != nil {
		t.Fatalf("解码坏图片：%v", err)
	}
	if len(messages) != 1 || len(messages[0].Images) != 0 {
		t.Fatalf("坏图片不应产生图片：%+v", messages)
	}
	if messages[0].Text != "[图片]" {
		t.Fatalf("坏图片应保留占位文本：%q", messages[0].Text)
	}
}
