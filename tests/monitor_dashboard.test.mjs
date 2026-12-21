import test from "node:test";
import assert from "node:assert/strict";
import { overviewStats, groupHours, historyLabel } from "../dataguard/workspace_assets/monitor_dashboard.mjs";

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
  assert.equal(incidentCategory("schema_changed"), "Качество данных");
  assert.equal(incidentCategory("source_unavailable"), "Доступность");
  assert.equal(incidentCategory("rule_breach:12"), "Правило пользователя");
  assert.equal(incidentCategory("budget_variance"), "План-факт");
});
