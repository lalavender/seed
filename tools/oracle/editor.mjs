// 从上游 @earendil-works/pi-tui 0.80.2 生成编辑器 fixture。
//
// 用法（在 tools/oracle 下）：node editor.mjs > ../../tests/tui/fixtures/editor.json
//
// 上游 Editor 只用到 tui.requestRender 与 tui.terminal.rows，这里给一个最小 stub，
// 因此不需要真实终端。按键按 handleInput 的原始字节序列喂入。

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { Editor } from "@earendil-works/pi-tui";

const here = dirname(fileURLToPath(import.meta.url));
const cases = JSON.parse(readFileSync(join(here, "cases.json"), "utf8"));

const theme = { borderColor: (text) => text };

/** 上游 Editor 只要一个能请求重绘、能读行数的 TUI；这里不渲染真实终端。 */
function createStubTui() {
	return {
		terminal: { rows: 24, columns: 80 },
		requestRender() {},
	};
}

const editor = cases.editor.map((item) => {
	const instance = new Editor(createStubTui(), theme, {});
	instance.setText(item.text);
	for (const key of item.keys) {
		instance.handleInput(key);
	}
	return {
		input: item.text,
		keys: item.keys,
		width: item.width,
		expected: {
			text: instance.getText(),
			cursor: instance.getCursor(),
			lines: instance.render(item.width),
		},
	};
});

process.stdout.write(`${JSON.stringify({ editor }, null, 2)}\n`);
