package settings

import (
	"testing"

	"seed-desktop/internal/ui/components"

	myui "github.com/egoist/mygo/ui"
)

func fontPickerView(font string, query *string, list *myui.ListState, chosen *string) View {
	return View{
		Palette:        components.NewPalette(myui.LightTheme()),
		State:          State{Font: font},
		BuiltinFonts:   []string{"BuiltinFont"},
		SystemFonts:    []string{"PingFang SC", "Songti SC"},
		FontQuery:      query,
		SystemFontList: list,
		OnFont:         func(name string) { *chosen = name },
	}
}

func TestFontPickerSeparatesBuiltinAndSystem(t *testing.T) {
	query := ""
	chosen := ""
	v := fontPickerView("Other", &query, &myui.ListState{}, &chosen)
	tt := myui.NewTester(func(c *myui.Context) {
		fontPicker(c, v)
	}, 600, 500)
	if !tt.HasText("内置字体") || !tt.HasText("系统字体") {
		t.Fatalf("字体应分组显示：%v", tt.Texts())
	}
	if err := tt.Click("BuiltinFont"); err != nil {
		t.Fatalf("选择内置字体：%v", err)
	}
	if chosen != "BuiltinFont" {
		t.Fatalf("内置字体选择 = %q", chosen)
	}
	if err := tt.Click("PingFang SC"); err != nil {
		t.Fatalf("选择系统字体：%v", err)
	}
	if chosen != "PingFang SC" {
		t.Fatalf("系统字体选择 = %q", chosen)
	}
}

func TestFontPickerFiltersSystemFonts(t *testing.T) {
	query := "song"
	chosen := ""
	v := fontPickerView("Other", &query, &myui.ListState{}, &chosen)
	tt := myui.NewTester(func(c *myui.Context) {
		fontPicker(c, v)
	}, 600, 500)
	if tt.HasText("PingFang SC") {
		t.Fatalf("不匹配的字体不应显示：%v", tt.Texts())
	}
	if !tt.HasText("Songti SC") {
		t.Fatalf("匹配的字体应显示：%v", tt.Texts())
	}
	if err := tt.Click("Songti SC"); err != nil {
		t.Fatalf("选择过滤后的字体：%v", err)
	}
	if chosen != "Songti SC" {
		t.Fatalf("过滤后选择 = %q", chosen)
	}
}
