package ui

import (
	"encoding/json"
	"os"
	"path/filepath"

	"github.com/egoist/mygo"
)

// appVersion 返回关于页展示的版本。打包构建使用 mygo 注入的版本；
// 直接 go run 时读取仓库中的 mygo.json，避免显示“开发构建”。
func appVersion() string {
	if version := mygo.App.Version(); version != "" {
		return version
	}
	return devVersion()
}

// devVersion 从当前目录向上查找 mygo.json，只接受 seed 的版本。
func devVersion() string {
	dir, err := os.Getwd()
	if err != nil {
		return ""
	}
	for {
		for _, rel := range []string{"mygo.json", filepath.Join("ui", "desktop", "mygo.json")} {
			if version := readMygoVersion(filepath.Join(dir, rel)); version != "" {
				return version
			}
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return ""
		}
		dir = parent
	}
}

// readMygoVersion 读取 mygo.json 的版本；文件不存在或不是 seed 时返回空。
func readMygoVersion(path string) string {
	data, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	var config struct {
		Name    string `json:"name"`
		Version string `json:"version"`
	}
	if json.Unmarshal(data, &config) != nil || config.Name != "seed" {
		return ""
	}
	return config.Version
}
