package chat

import (
	"bytes"
	"image"
	"image/color"
	"image/png"
	"testing"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/ui/components"
)

func testPNG(t *testing.T) []byte {
	t.Helper()
	img := image.NewRGBA(image.Rect(0, 0, 8, 8))
	for y := 0; y < 8; y++ {
		for x := 0; x < 8; x++ {
			img.Set(x, y, color.RGBA{R: 250, G: 10, B: 10, A: 255})
		}
	}
	var buf bytes.Buffer
	if err := png.Encode(&buf, img); err != nil {
		t.Fatalf("编码测试图片：%v", err)
	}
	return buf.Bytes()
}

func redPixels(img *image.RGBA) int {
	count := 0
	bounds := img.Bounds()
	for y := bounds.Min.Y; y < bounds.Max.Y; y++ {
		for x := bounds.Min.X; x < bounds.Max.X; x++ {
			pixel := img.RGBAAt(x, y)
			if pixel.R > 180 && pixel.G < 90 && pixel.B < 90 {
				count++
			}
		}
	}
	return count
}

func TestUserMessageRendersImage(t *testing.T) {
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current:     components.SessionView{ModelIndex: 0},
		Actions:     components.Actions{Copy: func(string) {}},
	}
	block := domain.Block{
		ID: "b1", Kind: domain.BlockUser, Text: "看看这张图",
		Images: []domain.Image{{MimeType: "image/png", Data: testPNG(t), Key: "render-user-image"}},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		userMessage(c, m, block)
	}, 800, 500)
	if !tt.HasText("看看这张图") {
		t.Fatalf("图片消息文本丢失：%v", tt.Texts())
	}
	if got := redPixels(tt.Image()); got < 100 {
		t.Fatalf("消息里的图片未渲染，红色像素 = %d", got)
	}
}

func TestUserMessageShowsImagePlaceholder(t *testing.T) {
	m := components.Model{
		Palette:     components.NewPalette(myui.LightTheme()),
		ModelLabels: []string{"模型"},
		Current:     components.SessionView{ModelIndex: 0},
	}
	block := domain.Block{
		ID: "b1", Kind: domain.BlockUser, Text: "坏图",
		Images: []domain.Image{{MimeType: "image/png", Data: []byte("not-an-image"), Key: "render-bad-image"}},
	}
	tt := myui.NewTester(func(c *myui.Context) {
		userMessage(c, m, block)
	}, 800, 400)
	if !tt.HasText("图片无法显示") {
		t.Fatalf("坏图片应显示占位：%v", tt.Texts())
	}
}
