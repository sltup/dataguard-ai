import test from "node:test";
import assert from "node:assert/strict";
import { setImmediate } from "node:timers/promises";
import { setupOneC, conclusion, rubles, activeClient, clientTitle } from "../dataguard/workspace_assets/one_c_demo.mjs";

test("equal totals with different documents are not a pass", () => {
  assert.match(conclusion({status:"mismatch", delta:0, break_at:"one_c_dwh"}), /операци/);
  assert.match(conclusion({status:"incomplete", delta:null}), /неполна/);
  assert.match(conclusion({status:"mismatch", delta:12000000, break_at:"one_c_dwh"}), /1С → DWH/);
  assert.match(conclusion({status:"mismatch", delta:12000000, break_at:"bank_one_c"}), /Выписка → 1С/);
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


import { setupOneCFiles, encodePackage } from "../dataguard/workspace_assets/one_c_files.mjs";
import { cashBars } from "../dataguard/workspace_assets/one_c_demo.mjs";

test("1C bars use one scale and preserve empty days", () => {
  const series = cashBars([{incoming:200, outgoing:50}, {incoming:0, outgoing:100}]);
  assert.deepEqual(series, [[100,25],[0,50]]);
  assert.deepEqual(cashBars([{incoming:0, outgoing:0}]), [[0,0]]);
  assert.deepEqual(cashBars([]), []);
});

test("three bounded file inputs preserve binary bytes without sending file names", async () => {
  const blob = new Blob([new Uint8Array([0, 192, 255])]);
  const files = [blob, blob, blob];
  assert.deepEqual(await encodePackage(files), {bank:"AMD/", one_c:"AMD/", dwh:"AMD/"});
  for (const bad of [null, new Blob(), new Blob([new Uint8Array(1048577)])]) {
    await assert.rejects(encodePackage([blob, blob, bad]), /1 МиБ/);
  }
});

test("revoked file access discards a late day report and resets the upload", async t => {
  class Element extends EventTarget {
    children = [];
    dataset = {};
    reset() { this.cleared = true; }
    replaceChildren(...items) { this.children = items; this.textContent = ""; }
    setAttribute() {}
  }
  const elements = new Map();
  const el = key => {
    if (!elements.has(key)) elements.set(key, new Element());
    return elements.get(key);
  };
  globalThis.document = {getElementById: el, createElement: () => new Element()};
  t.after(() => { delete globalThis.document; });
  let revision = 1, complete;
  const shared = {id:"shared", label:"Север", code:"north", owner:"team1", role:"member",
    suffix:"0001", revision:1, open_days:["2026-11-30"], report:null};
  const panel = setupOneCFiles(async path => {
    if (path === "one-c/clients") return {revision, clients:revision === 1 ? [shared] : []};
    assert.equal(path, "one-c/clients/shared/days/2026-11-30");
    return new Promise(resolve => { complete = resolve; });
  });
  el("oc-panel").open = true;
  el("oc-panel").dispatchEvent(new Event("toggle"));
  await setImmediate();
  assert.equal(el("oc-access").hidden, true);
  assert.equal(el("oc-detail").hidden, false);
  el("oc-overview").replaceChildren("private");
  el("oc-binding").textContent = "sensitive-client-key";
  el("oc-upload").cleared = false;
  el("oc-days").children.at(-1).onclick();
  panel.changed(++revision);
  assert.equal(el("oc-detail").hidden, true);
  assert.equal(el("oc-upload").cleared, true);
  assert.equal(el("oc-overview").children.length, 0);
  assert.equal(el("oc-binding").textContent, "");
  await setImmediate();
  complete(shared);
  await setImmediate();
  assert.equal(el("oc-detail").hidden, true);
  assert.equal(el("oc-clients").children.length, 0);
  assert.match(el("oc-note").textContent, /отозван/);
});

test("OData uses two uploads without transmitting connection settings", async () => {
  const blob = new Blob(["abc"]);
  assert.deepEqual(await encodePackage([blob,blob],"odata"),{bank:"YWJj",dwh:"YWJj",source:"odata"});
  await assert.rejects(encodePackage([blob,blob,blob],"odata"));
  await assert.rejects(encodePackage([blob,blob]));
});

test("direct 1C day separates net flow from balance, pending documents and empty days", async () => {
  const {daySummary} = await import("../dataguard/workspace_assets/one_c_files.mjs");
  const info = {day:"2026-11-30",posted:2,pending:1,incoming:"123456789012345.67",outgoing:"123456789012345.68",net:"-0.01"};
  const text = daySummary(info).replaceAll(/\s/g," ");
  assert.match(text,/123 456 789 012 345,67/);
  assert.match(text,/-0,01/);
  assert.match(text,/Не проведено · 1/);
  assert.doesNotMatch(text,/остаток|сверка пройдена/i);
  assert.match(daySummary({...info,posted:0,pending:0}), /Нет документов/);
});

test("owner day query sends only the selected preset and one-use credentials, clears secrets and hides stale totals", async t => {
  class Element extends EventTarget {
    children = [];
    reset() {}
    replaceChildren(...items) {this.children=items; this.textContent="";}
    setAttribute() {}
  }
  const elements = new Map();
  const el = key => {
    if (!elements.has(key)) elements.set(key, new Element());
    return elements.get(key);
  };
  globalThis.document = {getElementById: el, createElement: () => new Element()};
  t.after(() => { delete globalThis.document; });
  const calls = [];
  const item = {id:"test",label:"База",code:"team1",role:"owner",members:[],suffix:"1234",revision:0,
    open_days:[],report:null,odata_available:true,publications:[{id:"approved",label:"Офис"},{id:"second",label:"Филиал"}]};
  const panel = setupOneCFiles(async (path, body) => {
    if(path==="one-c/clients") return {clients:[item],revision:1};
    calls.push({path,body});
    return {day:body.day,posted:1,pending:0,incoming:"18.00",outgoing:"0.00",net:"18.00"};
  });
  el("oc-panel").open=true;
  el("oc-panel").dispatchEvent(new Event("toggle"));
  await setImmediate();
  assert.equal(el("oc-publication").children[0].value,"");
  el("oc-publication").value="approved";
  el("oc-login").value="synthetic";
  el("oc-password").value="test-only";
  el("oc-date").value="2026-11-30";
  el("oc-read").dispatchEvent(new Event("click"));
  assert.equal(el("oc-password").value,"");
  assert.equal(el("oc-login").value,"");
  await setImmediate();
  assert.deepEqual(calls,[{path:"one-c/odata/day",body:{client_id:"test",day:"2026-11-30",
    access:{publication:"approved",username:"synthetic",password:"test-only"}}}]);
  assert.match(el("oc-balances").textContent,/18,00/);
  panel.clear();
  assert.equal(el("oc-balances").textContent,"");
  assert.equal(el("oc-login").value,"");
});
