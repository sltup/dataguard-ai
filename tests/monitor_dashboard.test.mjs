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
