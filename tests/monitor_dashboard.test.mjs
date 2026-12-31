import test from "node:test";
import assert from "node:assert/strict";
import { overviewStats, groupHours, historyLabel } from "../dataguard/workspace_assets/monitor_dashboard.mjs";

test("logout aborts history, never reloads a closed account and stops stale support lookups", async t => {
  const {setupRules}=await import("../dataguard/workspace_assets/custom_rules.mjs");
  const elements={}, calls=[];
  const item=id=>elements[id]??={value:"",open:false,addEventListener(){},reset(){},
    replaceChildren(){},querySelector(){return {};},classList:{toggle(){}}};
  const old=globalThis.document;
  t.after(()=>{globalThis.document=old;});
  globalThis.document={getElementById:item};
  let release;
  const gate=new Promise(resolve=>{release=resolve;});
  const rules=setupRules({api:async(path,body,signal)=>{
    calls.push({path,signal});
    await gate;
    return {staff:true,items:[]};
  }});
  const archive=item("rule-archive");
  archive.open=true;
  const pending=[archive.ontoggle(),rules.tickets()];
  rules.clear();
  release();
  await Promise.all(pending);
  assert.deepEqual(calls.map(x=>x.path),["rules/history?","support/access"]);
  assert.equal(archive.open,false);
  assert.ok(calls.every(x=>x.signal?.aborted));
});

test("withdrawal and amendment are never counted as a data recovery", async () => {
  const {incidentStatus} = await import("../dataguard/workspace_assets/monitor_dashboard.mjs");
  const bars = groupHours([{at:0,opened:2,resolved:1,withdrawn:1},{at:1,opened:1,resolved:0,amended:1}]);
  assert.deepEqual(bars,[{at:0,opened:3,resolved:1,retired:2}]);
  assert.equal(incidentStatus("withdrawn"),"Основание утратило силу");
  assert.equal(incidentStatus("amended"),"Изменена редакция");
  assert.doesNotMatch(incidentStatus("unknown"),/устран|исправ|восстанов/i);
});

test("archive preview explains the exact count and never calls zero incidents a fix", async () => {
  const {withdrawalCount} = await import("../dataguard/workspace_assets/rule_archive.mjs");
  assert.equal(withdrawalCount(0),"Открытых инцидентов нет");
  for (const [n, noun] of [[1,"инцидент"], [2,"инцидента"], [5,"инцидентов"],
      [11,"инцидентов"], [21,"инцидент"], [24,"инцидента"]]) {
    assert.equal(withdrawalCount(n),"Снять с контроля " + n + " " + noun);
  }
});

test("paused and missing credentials are distinct from clean scheduled checks", () => {
  const item = (status, issues = []) => ({ status, issues });
  assert.deepEqual(overviewStats([item("paused"), item("needs_secret"), item("scheduled"), item("scheduled", ["a","b"])]),
    { healthy: 1, attention: 1, paused: 1, blocked: 1 });
  assert.deepEqual(overviewStats([]), { healthy: 0, attention: 0, paused: 0, blocked: 0 });
});

test("chart totals count openings separately from recoveries and unknown volume stays unknown", () => {
  const hours = Array.from({length:24}, (_,i) => ({at: i, opened:i===22?4:0, resolved:i===23?2:0}));
  const bars = groupHours(hours);
  assert.equal(bars.length, 12);
  assert.deepEqual(bars.at(-1), { at: 22, opened: 4, resolved: 2 });
  assert.match(historyLabel({at:"2026-12-01", rows:2, issues:0}), /2 строки/);
  assert.match(historyLabel({at:"2026-12-01", rows:null, issues:0}), /объём неизвестен/);
  assert.match(historyLabel({at:"2026-12-01", rows:0, issues:1}), /0 строк/);
});


import { budgetLine } from "../dataguard/workspace_assets/monitor_dashboard.mjs";
import { debtBars } from "../dataguard/workspace_assets/monitor_dashboard.mjs";

test("debt chart shows share of each group's balance and handles a settled group", () => {
  assert.deepEqual(debtBars({balance:"200", buckets:["100","50","25","0","25"]}), [50,25,12.5,0,12.5]);
  assert.deepEqual(debtBars({balance:"0", buckets:["0","0","0","0","0"]}), [0,0,0,0,0]);
});

test("budget presentation distinguishes zero plan, neutral lines, and revenue shortfall", () => {
  const item = {month:"2026-11", department:"Север", item:"Комиссия", currency:"RUB",
    kind:"income", plan:"120000", actual:"0", variance:"-120000", variance_pct:"-100",
    tolerance_pct:"0", status:"breach"};
  const cells = budgetLine(item);
  assert.match(cells.join(" "), /Недобор доходов/);
  assert.match(cells.join(" ").replace(/\s/g,""), /-120000/);
  assert.match(budgetLine({...item, kind:"expense", status:"breach", variance_pct:null}).join(" "), /Перерасход/);
  assert.match(budgetLine({...item, kind:"unknown", status:"unknown"}).join(" "), /Без оценки/);
});

import { salesChange } from "../dataguard/workspace_assets/monitor_dashboard.mjs";
test("sales changes distinguish a missed period and a fall in gross profit", () => {
  assert.match(salesChange({revenue_delta:"100",profit_delta:"-30"}), /выросла.*30/);
  assert.match(salesChange({revenue_delta:null,profit_delta:null}), /предыдущий месяц/);
  assert.match(salesChange({revenue_delta:"0",profit_delta:"0"}), /0/);
});

test("monitor attempt explains repeated failures and distinguishes successful recovery", async () => {
  const {attemptLabel} = await import("../dataguard/workspace_assets/monitor_dashboard.mjs");
  const attempt = {duration_ms:95, failures:2, cause:"lock", detail:"Блокировка чтения", at:"2026-12-01T10:00:00Z"};
  assert.match(attemptLabel(attempt), /95 мс.*2.*Блокировка чтения/s);
  assert.doesNotMatch(attemptLabel({...attempt, failures:0, cause:null, detail:null}), /сбо|Блокировк/i);
  assert.equal(attemptLabel(null), "");
});

test("monitor feed separates data issues, service failures and user rules", async () => {
  const { incidentCategory } = await import("../dataguard/workspace_assets/monitor_dashboard.mjs");
  assert.equal(incidentCategory("product_findings"), "Проверка продукта");
  assert.equal(incidentCategory("schema_changed"), "Качество данных");
  assert.equal(incidentCategory("source_unavailable"), "Доступность");
  assert.equal(incidentCategory("rule_breach:12"), "Правило пользователя");
  assert.equal(incidentCategory("report_rounding:12"), "Возможное округление");
  assert.equal(incidentCategory("report_difference:12"), "Сверка отчётности");
  assert.equal(incidentCategory("budget_variance"), "План-факт");
});

test("schema review never enrolls unchecked, failed or unchanged rows", async () => {
  const { actionFor } = await import("../dataguard/workspace_assets/schema_monitor.mjs");
  const row = {table:"credit", ticket:"catalog", plan:"preview", password:"ignored"};
  assert.equal(actionFor(row, false, 3600, "auto"), null);
  assert.equal(actionFor({table:"error"}, true, 3600, "auto"), null);
  assert.deepEqual(actionFor(row, true, 7200, "basic"), {route:"monitor/schema/apply",
    body:{table:"credit", ticket:"catalog", plan:"preview", mode:"basic", interval_seconds:7200}});
  const existing = {table:"old", existing:{interval_seconds:120,enabled:false}};
  assert.equal(actionFor(existing, false, 120, "auto"), null);
  assert.deepEqual(actionFor(existing, true, 3600, "auto"),
    {route:"monitor/settings",body:{table:"old", interval_seconds:3600, enabled:true}});
});

test("changing only the product policy preserves a pause and guards against stale edits", async () => {
  const { actionFor } = await import("../dataguard/workspace_assets/schema_monitor.mjs");
  const existing = {interval_seconds:3600,enabled:false,mode:"basic",revision:"stamp"};
  assert.deepEqual(actionFor({existing,table:"raw"}, false, 3600, "auto"),
    {route:"monitor/settings",body:{table:"raw",enabled:false,interval_seconds:3600,mode:"auto",revision:"stamp"}});
});
