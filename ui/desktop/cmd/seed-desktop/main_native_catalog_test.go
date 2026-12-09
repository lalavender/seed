//go:build !js

package main

import (
	"context"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"seed-desktop/internal/session"
)

// TestLimitCatalogCapsConcurrency 确认 catalog 扫描不会同时起超过上限的子进程。
func TestLimitCatalogCapsConcurrency(t *testing.T) {
	var active, peak atomic.Int32
	started := make(chan struct{}, 4)
	release := make(chan struct{})

	base := func(context.Context, string) ([]session.Entry, error) {
		current := active.Add(1)
		for {
			previous := peak.Load()
			if current <= previous || peak.CompareAndSwap(previous, current) {
				break
			}
		}
		started <- struct{}{}
		<-release
		active.Add(-1)
		return nil, nil
	}
	limited := limitCatalog(base, 2)

	var wg sync.WaitGroup
	for range 4 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, _ = limited(context.Background(), "~/x")
		}()
	}

	for range 2 {
		select {
		case <-started:
		case <-time.After(time.Second):
			t.Fatal("catalog 扫描未启动")
		}
	}
	if got := active.Load(); got != 2 {
		t.Fatalf("两个扫描启动后并发 = %d，期望 2", got)
	}
	if got := peak.Load(); got != 2 {
		t.Fatalf("峰值并发 = %d，期望 2", got)
	}

	close(release)
	wg.Wait()
	if got := peak.Load(); got > 2 {
		t.Fatalf("峰值并发 = %d，超过上限 2", got)
	}
}
