import test from "node:test";
import assert from "node:assert/strict";
import { confirmation, reading } from "../dataguard/workspace_assets/custom_rules.mjs";

test("explicit answer matches the exact draft and the frozen interval", () => {
  const draft = {token: "proposal", boundary_ok: false};
  for (const answer of ["", "yes", "not-sure"]) assert.throws(() => confirmation(draft, answer, "60"));
  assert.deepEqual(confirmation(draft, "no", "60"),
    {token: "proposal", confirmed: true, interval_seconds: 60, boundary_ok: false});
  assert.throws(() => confirmation(null, "no", "60"));
});

test("incomplete or failed readings never look healthy", () => {
  for (const status of ["unknown", "error", "pending", "paused", "breach"]) {
    assert.doesNotMatch(reading({status}), /Соблюдено/);
  }
  assert.match(reading({status: "pass"}), /Соблюдено/);
  assert.match(reading({status: "breach", detail: "2 из 5"}), /2 из 5/);
});
