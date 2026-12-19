import test from "node:test";
import assert from "node:assert/strict";
import { setImmediate } from "node:timers/promises";
import { setupOneC, conclusion, rubles, activeClient, clientTitle } from "../dataguard/workspace_assets/one_c_demo.mjs";

test("equal totals with different documents are not a pass", () => {
  assert.match(conclusion({status:"mismatch", delta:0, break_at:"one_c_dwh"}), /операци/);
  assert.match(conclusion({status:"incomplete", delta:null}), /неполна/);
  assert.match(conclusion({status:"mismatch", delta:12000000, break_at:"one_c_dwh"}), /1С → DWH/);
  assert.match(conclusion({status:"mismatch", delta:12000000, break_at:"bank_one_c"}), /Банк → 1С/);
  assert.equal(rubles(12000000).replace(/\s/g,""), "120000₽");
  assert.equal(rubles(null), "—");
});

test("same-named clients stay distinct and a revoked selection cannot silently target another client", () => {
  const personal = {id:"own", label:"Север", role:"owner"};
  const shared = {id:"other", label:"Север", role:"member", owner:"team1"};
  assert.equal(activeClient([personal, shared], null), personal);
  assert.equal(activeClient([shared, personal], shared.id), shared);
  assert.equal(activeClient([personal], shared.id), null);
  assert.equal(clientTitle(personal), "Север");
  assert.match(clientTitle(shared), /Север.*team1/);
});

test("live revocation clears a shared card even if the previous check replies late", async t => {
  class Element extends EventTarget {
    children = [];
    dataset = {};
    setAttribute() {}
    querySelector() { return this; }
    reset() {}
    replaceChildren(...items) { this.children = items; this.textContent = ""; }
  }
  const elements = new Map();
  const el = key => {
    if (!elements.has(key)) elements.set(key, new Element());
    return elements.get(key);
  };
  globalThis.document = {getElementById: el, createElement: () => new Element()};
  t.after(() => { delete globalThis.document; });
  const report = {status:"incomplete", case:"incomplete", account:"0001", date:"2026-11-30",
    sources:{}, differences:[], detail:"private detail"};
  const own = {id:"own", label:"Север", role:"owner", members:[], report};
  const shared = {id:"shared", label:"Север", role:"member", owner:"team1", can_change_case:true, report};
  let revision = 1, complete;
  const panel = setupOneC(async (path, body) => {
    if (path.endsWith("start")) return {revision, scenarios:{}, clients:revision === 1 ? [own, shared] : [own]};
    assert.equal(body.client_id, shared.id);
    return new Promise(resolve => { complete = resolve; });
  });
  el("onec").open = true;
  el("onec").dispatchEvent(new Event("toggle"));
  await setImmediate();
  el("onec-clients").children[1].onclick();
  assert.match(el("onec-meta").textContent, /team1/);
  el("onec-repeat").dispatchEvent(new Event("click"));
  panel.changed(++revision);
  assert.equal(el("onec-meta").textContent, "");
  await setImmediate();
  complete(shared);
  await setImmediate();
  assert.equal(el("onec-clients").children.length, 1);
  assert.equal(el("onec-detail").hidden, true);
  assert.match(el("onec-note").textContent, /отозван/);
  assert.equal(el("onec-help").textContent, "");
});
