package ui

import (
	"context"
	"errors"
	"testing"

	"seed-desktop/internal/session"
)

// 预览客户端启动中打开插件页应显示加载，而不是“会话尚未连接”的错误。
func TestOpenPluginsWhilePreviewLoading(t *testing.T) {
	a := newDraftApp("~/x")
	a.previewLoading = true
	a.previewWorkspace = "~/x"
	a.openPlugins()
	if a.plugins.Error != "" {
		t.Fatalf("预览启动中打开插件页不应报错：%q", a.plugins.Error)
	}
	if !a.plugins.Loading {
		t.Fatal("预览启动中打开插件页应处于加载中")
	}
}

// pluginRecorder 只实现 Plugins，记录插件页是否读取了预览客户端。
type pluginRecorder struct {
	session.Client
	called chan struct{}
}

func (r *pluginRecorder) Plugins(context.Context) (session.PluginList, error) {
	select {
	case r.called <- struct{}{}:
	default:
	}
	return session.PluginList{}, nil
}

// 预览客户端就绪后直接加载插件清单，不附着聊天会话。
func TestPluginsUsePreviewClient(t *testing.T) {
	a := newDraftApp("~/x")
	rec := &pluginRecorder{called: make(chan struct{}, 1)}
	a.preview = rec
	a.previewWorkspace = "~/x"
	a.openPlugins()
	select {
	case <-rec.called:
	default:
		t.Fatal("插件页应读取预览客户端")
	}
	if a.pending.client != nil {
		t.Fatal("插件页不应附着聊天会话")
	}
}

// 预览客户端启动失败时插件页显示错误，而不是一直停在加载中。
func TestPluginsFailWhenPreviewFails(t *testing.T) {
	a := newDraftApp("~/x")
	a.factory = func(string, string, session.Launch) (session.Client, error) {
		return nil, errors.New("启动失败")
	}
	a.openPlugins()
	if a.plugins.Loading || a.plugins.Error != "启动失败" {
		t.Fatalf("预览失败应写入插件页：loading=%v err=%q", a.plugins.Loading, a.plugins.Error)
	}
}
