//go:build js

// Package main 启动 seed 浏览器预览，使用内置事件流，不访问文件系统。
package main

import (
	"context"
	"log"

	"seed-desktop/internal/session"
	"seed-desktop/internal/session/fake"
	"seed-desktop/internal/ui"
)

func main() {
	workspace := "~/Documents/my-pi"
	catalog := func(ctx context.Context, dir string) ([]session.Entry, error) {
		if dir != workspace {
			return nil, nil
		}
		return []session.Entry{
			{ID: "preview", Title: "TUI 差分渲染分析"},
			{ID: "preview-2", Title: "RPC 模式重构"},
		}, nil
	}
	factory := func(_, _ string, launch session.Launch) (session.Client, error) {
		client := fake.NewPreview()
		client.ApplyLaunch(launch)
		return client, nil
	}
	if err := ui.Run(ui.Options{Factory: factory, Catalog: catalog, Workspace: workspace}); err != nil {
		log.Fatal(err)
	}
}
