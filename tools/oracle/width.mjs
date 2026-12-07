// 从上游 @earendil-works/pi-tui 0.80.2 生成文本布局 fixture。
//
// 用法（在 tools/oracle 下）：node width.mjs > ../../tests/tui/fixtures/text.json
//
// 只调上游实现，不重新实现任何布局逻辑；Python 侧的对照在同名测试里。

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import {
	truncateToWidth,
	visibleWidth,
	wrapTextWithAnsi,
} from "@earendil-works/pi-tui";

const here = dirname(fileURLToPath(import.meta.url));
const cases = JSON.parse(readFileSync(join(here, "cases.json"), "utf8"));

const text = {
	width: cases.width.map((input) => ({
		input,
		expected: visibleWidth(input),
	})),
	wrap: cases.wrap.map(({ text: input, width }) => ({
		input,
		width,
		expected: wrapTextWithAnsi(input, width),
	})),
	truncate: cases.truncate.map(({ text: input, maxWidth, ellipsis, pad }) => {
		const options = {};
		if (ellipsis !== undefined) options.ellipsis = ellipsis;
		if (pad !== undefined) options.pad = pad;
		return {
			input,
			maxWidth,
			ellipsis: ellipsis ?? "...",
			pad: pad ?? false,
			expected: truncateToWidth(input, maxWidth, options.ellipsis, options.pad),
		};
	}),
};

process.stdout.write(`${JSON.stringify(text, null, 2)}\n`);
