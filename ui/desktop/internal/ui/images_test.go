package ui

import (
	"bytes"
	"image"
	"image/color"
	"image/png"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"seed-desktop/internal/ui/components/sidebar"
)

func writeTestPNG(t *testing.T, path string) []byte {
	t.Helper()
	img := image.NewRGBA(image.Rect(0, 0, 2, 2))
	img.Set(0, 0, color.RGBA{R: 255, A: 255})
	var buffer bytes.Buffer
	if err := png.Encode(&buffer, img); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, buffer.Bytes(), 0o644); err != nil {
		t.Fatal(err)
	}
	return buffer.Bytes()
}

func TestAddImageFile(t *testing.T) {
	a, c := newCommandChat()
	path := filepath.Join(t.TempDir(), "a.png")
	data := writeTestPNG(t, path)
	if !a.addImageFile(c, path) {
		t.Fatal("PNG 应被接受")
	}
	if len(c.images) != 1 {
		t.Fatalf("图片数量不符：%d", len(c.images))
	}
	image := c.images[0]
	if image.Name != "a.png" || image.MimeType != "image/png" ||
		image.Source == nil || !bytes.Equal(image.Data, data) {
		t.Fatalf("图片字段不符：%+v", image)
	}
	a.removeImage(c, 0)
	if len(c.images) != 0 {
		t.Fatalf("移除后仍有图片：%+v", c.images)
	}
}

func TestAddImageFileRejectsUnsupported(t *testing.T) {
	a, c := newCommandChat()
	path := filepath.Join(t.TempDir(), "a.txt")
	if err := os.WriteFile(path, []byte("text"), 0o644); err != nil {
		t.Fatal(err)
	}
	if a.addImageFile(c, path) {
		t.Fatal("非图片不应被接受")
	}
	last := c.state.Blocks[len(c.state.Blocks)-1]
	if !strings.Contains(last.Text, "不支持") {
		t.Fatalf("应提示格式不支持：%+v", last)
	}
}

func TestAddImageHonorsLimit(t *testing.T) {
	a, c := newCommandChat()
	c.images = make([]chatImage, maxPendingImages)
	path := filepath.Join(t.TempDir(), "a.png")
	writeTestPNG(t, path)
	if a.addImageFile(c, path) {
		t.Fatal("超过上限不应继续添加")
	}
	last := c.state.Blocks[len(c.state.Blocks)-1]
	if !strings.Contains(last.Text, "最多") {
		t.Fatalf("应提示图片数量上限：%+v", last)
	}
}

func TestSendQueuesImagesWhileConnecting(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.attached = true
	c.connecting = true
	a.chats = []*chat{c}
	a.selected = c.id
	c.images = []chatImage{{Name: "a.png", MimeType: "image/png", Data: []byte("x")}}
	a.send(c, "问题")
	if c.pendingPrompt != "问题" || len(c.pendingImages) != 1 || len(c.images) != 0 {
		t.Fatalf("连接中未排队图片：%+v", c)
	}
}

func TestSendImageOnly(t *testing.T) {
	a := &app{side: sidebar.New()}
	c := newChat("s1", "会话", "~/x", 0, false)
	c.attached = true
	c.connecting = true
	a.chats = []*chat{c}
	a.selected = c.id
	c.images = []chatImage{{Name: "a.png", MimeType: "image/png", Data: []byte("x")}}
	a.send(c, "")
	if c.pendingPrompt != "" || len(c.pendingImages) != 1 || c.draft != "" {
		t.Fatalf("图片-only 消息未排队：%+v", c)
	}
}
