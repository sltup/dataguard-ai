import test from "node:test";
import assert from "node:assert/strict";
import { conclusion, rubles } from "../dataguard/workspace_assets/one_c_demo.mjs";

test("equal totals with different documents are not a pass", () => {
  assert.match(conclusion({status:"mismatch", delta:0, break_at:"one_c_dwh"}), /операци/);
  assert.match(conclusion({status:"incomplete", delta:null}), /неполна/);
  assert.match(conclusion({status:"mismatch", delta:12000000, break_at:"one_c_dwh"}), /1С → DWH/);
  assert.match(conclusion({status:"mismatch", delta:12000000, break_at:"bank_one_c"}), /Банк → 1С/);
  assert.equal(rubles(12000000).replace(/\s/g,""), "120000₽");
  assert.equal(rubles(null), "—");
});
