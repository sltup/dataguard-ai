import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { detect, inferRisk, runScenario } from "./dist/models.mjs";

const data = JSON.parse(await readFile(new URL("./dist/demo.json", import.meta.url), "utf8"));

for (const scenario of Object.values(data.scenarios)) {
  const { signals, risk } = runScenario(data, scenario.id, scenario.telemetry);
  for (const signal of signals) {
    const expected = scenario.expected[signal.metric];
    assert.equal(signal.status, expected.status);
    assert.equal(signal.observed, expected.observed);
    assert.equal(signal.pValue, expected.p_value);
    assert.equal(signal.center, expected.baseline_median);
  }
  assert.ok(Math.abs(risk - scenario.expectedRisk) < 1e-10);
}

const healthy = data.scenarios.healthy.telemetry;
const stressed = { lag: 65, retries: 5, queue: 93, throughput: 21 };
assert.ok(inferRisk(data.risk, healthy) < data.risk.threshold);
assert.ok(inferRisk(data.risk, stressed) > data.risk.threshold);
assert.equal(detect([4, 4], 99, 0.05).status, "insufficient_history");
assert.equal(detect(Array(90).fill(0), 0, 0.05).pValue, 1);
assert.throws(() => runScenario(data, "other", healthy), /сценарий/i);

console.log("Parity with Python checked for all three scenarios. Live feature changes affect risk.");
