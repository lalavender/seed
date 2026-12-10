package settings

import "testing"

func TestStateOpenClose(t *testing.T) {
	var s State
	s.OpenPage()
	if !s.Open {
		t.Fatal("OpenPage 应打开设置页")
	}
	s.Close()
	if s.Open {
		t.Fatal("Close 应关闭设置页")
	}
}

func TestSelectCategory(t *testing.T) {
	var s State
	s.Select(1)
	if s.Category != 1 {
		t.Fatalf("分类未切换：%d", s.Category)
	}
	s.Select(-1)
	s.Select(len(Categories))
	if s.Category != 1 {
		t.Fatalf("越界分类应被忽略：%d", s.Category)
	}
}

func TestSetFont(t *testing.T) {
	var s State
	s.SetFont("JetBrains Mono")
	if s.Font != "JetBrains Mono" {
		t.Fatalf("字体未更新：%q", s.Font)
	}
}

func TestCategoriesHaveIcons(t *testing.T) {
	if len(Categories) < 3 {
		t.Fatalf("分类数量不足：%d", len(Categories))
	}
	for _, category := range Categories {
		if category.Name == "" || category.Icon == nil {
			t.Fatalf("分类缺少名称或图标：%+v", category)
		}
	}
	if iconBack == nil || iconSettings == nil || iconModel == nil || iconInfo == nil {
		t.Fatal("设置页图标未解析")
	}
}
