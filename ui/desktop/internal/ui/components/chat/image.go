package chat

import (
	"crypto/sha256"
	"encoding/hex"
	"sync"

	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/domain"
	"seed-desktop/internal/ui/components"
)

// maxDecodedImages 限制解码缓存，避免长会话累积大量位图。
const maxDecodedImages = 64

// imageCache 保存已解码的图片，避免滚动或流式刷新时反复解码同一张图。
var imageCache = struct {
	sync.Mutex
	entries map[string]myui.ImageSource
	order   []string
}{entries: map[string]myui.ImageSource{}}

// decodeCachedImage 解码并缓存图片；解码失败时缓存 nil，避免反复尝试。
func decodeCachedImage(image domain.Image) myui.ImageSource {
	if len(image.Data) == 0 {
		return nil
	}
	key := image.Key
	if key == "" {
		sum := sha256.Sum256(image.Data)
		key = hex.EncodeToString(sum[:])
	}

	imageCache.Lock()
	if source, ok := imageCache.entries[key]; ok {
		imageCache.Unlock()
		return source
	}
	imageCache.Unlock()

	source, err := myui.DecodeImage(image.Data)
	if err != nil {
		source = nil
	}

	imageCache.Lock()
	defer imageCache.Unlock()
	if cached, ok := imageCache.entries[key]; ok {
		return cached
	}
	if len(imageCache.order) >= maxDecodedImages {
		oldest := imageCache.order[0]
		imageCache.order = imageCache.order[1:]
		delete(imageCache.entries, oldest)
	}
	imageCache.entries[key] = source
	imageCache.order = append(imageCache.order, key)
	return source
}

// messageImages 渲染消息里的图片缩略图；单张更大，多张按行排列。
func messageImages(c *myui.Context, m components.Model, images []domain.Image) {
	if len(images) == 0 {
		return
	}
	p := m.Palette
	width, height := float32(165), float32(120)
	switch len(images) {
	case 1:
		width, height = 260, 180
	case 2:
		width, height = 200, 150
	}
	const perRow = 3
	myui.Column(c).Gap(6).Children(func() {
		for start := 0; start < len(images); start += perRow {
			end := min(start+perRow, len(images))
			myui.Row(c).Gap(6).Children(func() {
				for _, image := range images[start:end] {
					source := decodeCachedImage(image)
					if source == nil {
						placeholder := myui.Box(c).Size(width, height).Radius(8).
							Background(p.UserBubble()).Border(1, p.Border()).Center()
						placeholder.Children(func() {
							myui.Text(c, "图片无法显示").FontSize(10.5).TextColor(p.Muted())
						})
						continue
					}
					view := myui.Image(c, source).Width(width).Height(height).
						Radius(8).Fit(myui.Contain).Clip()
					if image.MimeType != "" {
						view.Tooltip(image.MimeType)
					}
				}
			})
		}
	})
}
