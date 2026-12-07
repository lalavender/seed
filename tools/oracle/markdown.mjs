// 从上游 @earendil-works/pi-tui 0.80.2 生成 Markdown 渲染 fixture。
//
// 用法（在 tools/oracle 下）：node markdown.mjs > ../../tests/tui/fixtures/markdown.json
//
// theme 刻意输出 SGR 而非恒等文本：真实调用方传的是带颜色的 theme，只有这样才能
// 覆盖 "ANSI 比较 SGR 属性而非字节" 这条规则。Python 侧用同样的 SGR 序列构造 theme。

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { Markdown } from "@earendil-works/pi-tui";

const here = dirname(fileURLToPath(import.meta.url));
const cases = JSON.parse(readFileSync(join(here, "cases.json"), "utf8"));

/** 把文本包进给定 SGR 序列；两侧 fixture 用同一组码值。 */
const sgr = (codes) => (text) => `\u001b[${codes}m${text}\u001b[0m`;

const theme = {
	heading: sgr("1;4"),
	link: sgr("4"),
	linkUrl: sgr("2"),
	code: sgr("33"),
	codeBlock: sgr("32"),
	codeBlockBorder: sgr("2"),
	quote: sgr("36"),
	quoteBorder: sgr("2"),
	hr: sgr("2"),
	listBullet: sgr("33"),
	bold: sgr("1"),
	italic: sgr("3"),
	strikethrough: sgr("9"),
	underline: sgr("4"),
};

const markdown = cases.markdown.map((item) => {
	const options = {};
	if (item.preserveOrderedListMarkers !== undefined) {
		options.preserveOrderedListMarkers = item.preserveOrderedListMarkers;
	}
	const component = new Markdown(
		item.text,
		item.paddingX,
		item.paddingY,
		theme,
		undefined,
		options,
	);
	return {
		input: item.text,
		width: item.width,
		paddingX: item.paddingX,
		paddingY: item.paddingY,
		preserveOrderedListMarkers: item.preserveOrderedListMarkers ?? false,
		expected: component.render(item.width),
	};
});

process.stdout.write(`${JSON.stringify({ markdown }, null, 2)}\n`);
