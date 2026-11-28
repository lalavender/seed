import assert from "node:assert/strict"
import test from "node:test"

import { agent, connect } from "./seed.agent.js"

const gateway = {
  url: "http://127.0.0.1:3425",
  v1: "http://127.0.0.1:3425/v1",
  key: "magpie-seed",
}

const model = {
  id: "modelscope/vendor/Model-1017",
  name: "Model 1017",
  context: 1048576,
  output: 384000,
  images: true,
  efforts: ["none", "low", "high", "max"],
  pricing: {
    prompt: "0.00000015",
    completion: "0.0000006",
    input_cache_read: "0.000000003",
  },
}

const output = (models = [model]) => connect({ gateway, models })

test("registers seed's two files and no agent.model", () => {
  assert.equal(agent.id, "seed")
  assert.equal(agent.bin, "seed")
  assert.equal(agent.dir, "~/.seed/agent")
  assert.equal(agent.config, "~/.seed/agent/models.json")
  assert.equal(agent.format, "json")
  assert.equal(agent.model, undefined)
  assert.deepEqual(agent.startup, {
    config: "~/.seed/agent/settings.json",
    format: "json",
    model: "defaultModel",
    keys: { defaultProvider: "magpie" },
  })
  assert.deepEqual(agent.ua, ["seed"])
  assert.equal(agent.library.instructions, "~/.seed/agent/AGENTS.md")
  assert.equal(agent.library.skills, "~/.seed/agent/skills")
})

test("writes one provider restore unit", () => {
  const out = output()
  assert.deepEqual(Object.keys(out), ["providers.magpie"])
  const provider = out["providers.magpie"]
  assert.equal(provider.name, "Magpie")
  assert.equal(provider.baseUrl, gateway.v1)
  assert.equal(provider.apiKey, gateway.key)
  assert.equal(provider.api, "openai-completions")
  assert.equal(provider.compat.sendSessionAffinityHeaders, true)
})

test("maps a gateway model to seed's models.json entry", () => {
  const [entry] = output()["providers.magpie"].models
  assert.equal(entry.id, model.id)
  assert.equal(entry.name, model.name)
  assert.deepEqual(entry.input, ["text", "image"])
  assert.equal(entry.reasoning, true)
  assert.equal(entry.contextWindow, 1048576)
  assert.equal(entry.maxTokens, 384000)
  assert.deepEqual(entry.thinkingLevelMap, {
    off: "none",
    minimal: null,
    low: "low",
    medium: null,
    high: "high",
    xhigh: null,
    max: "max",
  })
})

test("moves pricing from USD/token to seed's USD/million tokens", () => {
  const [entry] = output()["providers.magpie"].models
  assert.deepEqual(entry.cost, {
    input: 0.15,
    output: 0.6,
    cacheRead: 0.003,
    cacheWrite: 0,
  })
})

test("leaves unknown limits and prices out", () => {
  const [entry] = output([{ id: "relay/plain", efforts: [] }])["providers.magpie"]
    .models
  assert.deepEqual(entry, {
    id: "relay/plain",
    name: "relay/plain",
    input: ["text"],
    reasoning: false,
  })
})

test("keeps a published output limit inside a known context window", () => {
  const [entry] = output([
    { id: "relay/wide", context: 8192, output: 32768, efforts: [] },
  ])["providers.magpie"].models
  assert.equal(entry.contextWindow, 8192)
  assert.equal(entry.maxTokens, 8192)
  assert.equal(entry.cost, undefined)
})

test("replaces the catalog and keeps ids with slashes", () => {
  assert.deepEqual(
    output([{ id: "group/cheap-first", efforts: [] }])["providers.magpie"].models
      .map((m) => m.id),
    ["group/cheap-first"],
  )
  assert.deepEqual(output([])["providers.magpie"].models, [])
})

test("does not mutate host input", () => {
  const input = {
    gateway: { ...gateway },
    models: [{ ...model, efforts: [...model.efforts], pricing: { ...model.pricing } }],
  }
  const before = JSON.stringify(input)
  connect(input)
  assert.equal(JSON.stringify(input), before)
})
