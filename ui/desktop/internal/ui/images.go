package ui

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"github.com/egoist/mygo"
	myui "github.com/egoist/mygo/ui"

	"seed-desktop/internal/session"
	"seed-desktop/internal/ui/components"
)

const (
	// maxPendingImages 是一条消息最多附加的图片数。
	maxPendingImages = 4
	// maxImageBytes 是单张图片的原始字节上限；base64 后仍需低于常见模型限制。
	maxImageBytes = 3 * 1024 * 1024
)

// imageMIMETypes 是输入框支持的图片扩展名与对应媒体类型。
var imageMIMETypes = map[string]string{
	".png":  "image/png",
	".jpg":  "image/jpeg",
	".jpeg": "image/jpeg",
	".gif":  "image/gif",
	".webp": "image/webp",
}

// chatImage 是输入框中待发送的一张图片。
type chatImage struct {
	Name     string
	MimeType string
	Data     []byte
	Source   myui.ImageSource
}

// attachImages 打开图片选择器并把选中的图片加入待发送列表。
func (a *app) attachImages(c *chat) {
	paths, err := mygo.Dialog.Open(mygo.OpenDialogOptions{
		Parent:   a.win,
		Title:    "添加图片",
		Multiple: true,
		Filters:  []mygo.FileFilter{{Name: "图片", MIMETypes: []string{"image/*"}}},
	})
	if err != nil || len(paths) == 0 {
		return
	}
	for _, path := range paths {
		a.addImageFile(c, path)
	}
	a.refresh()
}

// addImageFile 读取并校验一张图片；成功时追加到待发送列表。
func (a *app) addImageFile(c *chat, path string) bool {
	if len(c.images) >= maxPendingImages {
		a.notice(c, fmt.Sprintf("最多附加 %d 张图片", maxPendingImages))
		return false
	}
	mimeType := imageMIMETypes[strings.ToLower(filepath.Ext(path))]
	if mimeType == "" {
		a.notice(c, "不支持的图片格式："+filepath.Base(path))
		return false
	}
	info, err := os.Stat(path)
	if err != nil {
		a.notice(c, "读取图片失败："+err.Error())
		return false
	}
	if info.Size() > maxImageBytes {
		a.notice(c, fmt.Sprintf("图片过大（%d KB），请使用小于 %d MB 的图片",
			info.Size()/1024, maxImageBytes/1024/1024))
		return false
	}
	data, err := os.ReadFile(path)
	if err != nil {
		a.notice(c, "读取图片失败："+err.Error())
		return false
	}
	source, err := myui.DecodeImage(data)
	if err != nil {
		a.notice(c, "无法解析图片："+filepath.Base(path))
		return false
	}
	c.images = append(c.images, chatImage{
		Name:     filepath.Base(path),
		MimeType: mimeType,
		Data:     data,
		Source:   source,
	})
	return true
}

// pasteImage 把剪贴板中的图片加入待发送列表；没有图片时返回 false。
func (a *app) pasteImage(c *chat) bool {
	data := mygo.Clipboard.ReadImage()
	if len(data) == 0 {
		return false
	}
	if len(c.images) >= maxPendingImages {
		a.notice(c, fmt.Sprintf("最多附加 %d 张图片", maxPendingImages))
		return true
	}
	if len(data) > maxImageBytes {
		a.notice(c, fmt.Sprintf("图片过大，请使用小于 %d MB 的图片", maxImageBytes/1024/1024))
		return true
	}
	source, err := myui.DecodeImage(data)
	if err != nil {
		a.notice(c, "无法解析剪贴板图片")
		return true
	}
	c.images = append(c.images, chatImage{
		Name:     "剪贴板图片",
		MimeType: "image/png",
		Data:     data,
		Source:   source,
	})
	a.refresh()
	return true
}

// removeImage 从待发送列表移除一张图片。
func (a *app) removeImage(c *chat, index int) {
	if index < 0 || index >= len(c.images) {
		return
	}
	c.images = append(c.images[:index], c.images[index+1:]...)
	a.refresh()
}

// pendingImages 把待发送图片投影为输入框的缩略图数据。
func pendingImages(images []chatImage) []components.PendingImage {
	if len(images) == 0 {
		return nil
	}
	out := make([]components.PendingImage, len(images))
	for i, image := range images {
		out[i] = components.PendingImage{Name: image.Name, Source: image.Source}
	}
	return out
}

// toSessionImages 把待发送图片投影为线路上的图片内容。
func toSessionImages(images []chatImage) []session.Image {
	if len(images) == 0 {
		return nil
	}
	out := make([]session.Image, len(images))
	for i, image := range images {
		out[i] = session.Image{Data: image.Data, MimeType: image.MimeType}
	}
	return out
}
