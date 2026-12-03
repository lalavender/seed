package ui

import _ "embed"

// iconPNG 是应用图标；嵌入二进制后，运行时不再依赖安装目录里的图片文件。
//
//go:embed assets/icon.png
var iconPNG []byte
