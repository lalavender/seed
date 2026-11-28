// seed 作为 magpie agent：提供商目录写在 ~/.seed/agent/models.json，
// 新会话模型写在 ~/.seed/agent/settings.json，和 magpie 自带的 Pi 适配器一致。
//
// connect 只返回 providers.magpie 一个键，magpie 会把它作为一个整体写入、
// 备份和恢复，因此用户自己的其他 provider 不会被改动。
export const agent = {
  id: "seed",
  name: "seed",
  icon: "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCI+PHJlY3Qgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0IiByeD0iMTQiIGZpbGw9IiMwZjE3MmEiLz48cGF0aCBkPSJNMTggNDBjMC0xMiAxMC0yMiAyMi0yMiAwIDEyLTEwIDIyLTIyIDIyeiIgZmlsbD0iIzM0ZDM5OSIvPjxwYXRoIGQ9Ik0zMiA1MlYzNCIgc3Ryb2tlPSIjZTJlOGYwIiBzdHJva2Utd2lkdGg9IjQiIHN0cm9rZS1saW5lY2FwPSJyb3VuZCIvPjxwYXRoIGQ9Ik0zMiA0MGw4LTgiIHN0cm9rZT0iI2UyZThmMCIgc3Ryb2tlLXdpZHRoPSIzIiBzdHJva2UtbGluZWNhcD0icm91bmQiLz48L3N2Zz4=",
  bin: "seed",
  dir: "~/.seed/agent",
  config: "~/.seed/agent/models.json",
  format: "json",
  startup: {
    config: "~/.seed/agent/settings.json",
    format: "json",
    model: "defaultModel",
    keys: { defaultProvider: "magpie" },
  },
  ua: ["seed"],
  library: {
    instructions: "~/.seed/agent/AGENTS.md",
    skills: "~/.seed/agent/skills",
  },
  notice:
    "新开的 seed 会话从这个模型开始；seed 在启动时读取 models.json 和 settings.json，改完请重启 seed。New seed sessions start on this model; restart seed to pick up the new catalog.",
}

const LEVELS = ["off", "minimal", "low", "medium", "high", "xhigh", "max"]

// magpie 的 pricing 单位是 USD/token，seed 的 cost 单位是 USD/百万 token。
// 用十进制移位而不是浮点乘法，避免 0.0000003 变成 0.29999999999999993。
function perMillion(value) {
  if (value === undefined || value === null || value === "") return 0
  const s = String(value)
  if (s.includes("e") || s.includes("E")) return Number(s) * 1e6
  const dot = s.indexOf(".")
  if (dot < 0) return Number(s) * 1e6
  const whole = s.slice(0, dot)
  const frac = s.slice(dot + 1).padEnd(6, "0")
  const shifted = (whole + frac.slice(0, 6)).replace(/^0+/, "") || "0"
  const rest = frac.slice(6).replace(/0+$/, "")
  return Number(rest ? shifted + "." + rest : shifted)
}

function modelEntry(model) {
  const efforts = model.efforts || []
  const entry = {
    id: model.id,
    name: model.name || model.id,
    input: model.images ? ["text", "image"] : ["text"],
    reasoning: efforts.length > 0,
  }
  // 未知上限交给 seed 的默认值；0 在它的 schema 里没有意义。
  if (model.context > 0) entry.contextWindow = model.context
  if (model.output > 0) {
    entry.maxTokens =
      model.context > 0 ? Math.min(model.output, model.context) : model.output
  }
  if (model.pricing) {
    entry.cost = {
      input: perMillion(model.pricing.prompt),
      output: perMillion(model.pricing.completion),
      cacheRead: perMillion(model.pricing.input_cache_read),
      cacheWrite: perMillion(model.pricing.input_cache_write),
    }
  }
  if (efforts.length > 0) {
    entry.thinkingLevelMap = {}
    for (const level of LEVELS) {
      const effort = level === "off" ? "none" : level
      entry.thinkingLevelMap[level] = efforts.includes(effort) ? effort : null
    }
  }
  return entry
}

export function connect({ gateway, models }) {
  return {
    "providers.magpie": {
      name: "Magpie",
      baseUrl: gateway.v1,
      apiKey: gateway.key,
      api: "openai-completions",
      compat: { sendSessionAffinityHeaders: true },
      models: models.map(modelEntry),
    },
  }
}
