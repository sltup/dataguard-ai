import test from "node:test";
import assert from "node:assert/strict";
import { previewLines, confirmPreview, calculationLines } from "../dataguard/workspace_assets/file_preview.mjs";

test("rebuild forecasts distinguish unverifiable data from a successful monitor check",()=>{
  const trial={day:"2025-12-31",summary:"Договоры",differences:0,status:"pass",incomplete:false,detail:"Проверено"};
  const ok=calculationLines(trial).join(" ");
  assert.match(ok,/Расхождений после пересчёта — 0/);
  assert.match(ok,/2025-12-31/);
  assert.match(ok,/повторной проверки/);
  const missing=calculationLines({...trial,status:"unknown",incomplete:true}).join(" ");
  assert.doesNotMatch(missing,/расхождений после пересчёта — 0/i);
  assert.match(missing,/Недостаточно данных/);
  const mixed=calculationLines({...trial,status:"breach",incomplete:true,differences:2}).join(" ");
  assert.match(mixed,/Недостаточно данных/);
  assert.match(mixed,/2/);
});

test("budget preview distinguishes lost coverage from cleared breaches and preserves decimals", () => {
  const b = {matched:1, removed:1, added:0, changed:1, new_breaches:0, cleared:0, total_groups:1,
    groups:[{month:"2026-11", kind:"expense", currency:"USD", plan_delta:"0", actual_delta:"0.01"}],
    examples:[{action:"removed", month:"2026-11", currency:"USD", kind:"expense", department:"ИТ", item:"Аренда",
      before:["20","9007199254740993.01","5","breach"]}]};
  const text = previewLines(b).join(" ");
  assert.match(text, /Пропало 1/);
  assert.match(text, /\+0,01/);
  assert.match(text, /9 007 199 254 740 993,01/);
  assert.match(text, /Аренда/);
  assert.match(text, /не закрывает/);
  assert.match(previewLines({excluded_before:0, excluded_after:2}).join(" "), /0 → 2/);
});

test("cancel after approval cannot reuse a previous dialog result", async () => {
  const dialog = new EventTarget();
  dialog.returnValue = "replace";
  dialog.showModal = () => queueMicrotask(() => dialog.dispatchEvent(new Event("close")));
  assert.equal(await confirmPreview(dialog), false);
  dialog.showModal = () => { dialog.returnValue = "replace"; dialog.dispatchEvent(new Event("close")); };
  assert.equal(await confirmPreview(dialog), true);
});

test("sales preview shows matched margins without assigning zero to absent months", async () => {
  const {salesLines} = await import("../dataguard/workspace_assets/file_preview.mjs");
  const text = salesLines({matched:2, added:0, removed:1, total_groups:2, groups:[
    {month:"2026-12", currency:"RUB", revenue_delta:"100", profit_delta:"-10", margin_before:"40",
      margin_after:"30", drivers:[{name:"B", change:"-30"}], added:[], removed:[]},
    {month:"2026-11", currency:"USD", revenue_delta:null, profit_delta:null, margin_before:null,
      margin_after:null, drivers:[], added:[], removed:["Service"]},
  ]}).join(" ");
  assert.match(text, /40% → 30%/);
  assert.match(text, /B.*-30/);
  assert.match(text, /Service/);
  assert.match(text, /Нет общих групп/);
});

test("debt preview separates snapshot coverage from obligation changes", async () => {
  const {debtLines} = await import("../dataguard/workspace_assets/file_preview.mjs");
  const diff = {added_dates:["2026-12-31"], removed_dates:["2026-10-31"], shared_dates:1,
    matched:1, added:0, removed:0, total_groups:1,
    groups:[{date:"2026-11-30", kind:"receivable", currency:"RUB", balance_delta:"-40000.01",
      overdue_delta:"-160000.01", due_changes:1, added:0, removed:0, examples:[
        {counterparty:"А", obligation:"01", due_before:"2026-11-01", due_after:"2026-11-30",
          balance_before:"160000.01", balance_after:"120000"}]}]};
  const text = debtLines(diff).join(" ");
  assert.match(text, /Новые срезы.*2026-12-31/);
  assert.match(text, /Пропавшие срезы.*2026-10-31/);
  assert.match(text, /2026-11-01 → 2026-11-30/);
  assert.match(text, /-160 000,01/);
  assert.match(debtLines({...diff, shared_dates:0, groups:[]}).join(" "), /Нет общих дат/);
  assert.match(debtLines({excluded_before:0, excluded_after:2}).join(" "), /0 → 2/);
});

test("cashflow preview explains equal net and separates dates outside coverage", async () => {
  const {cashflowLines} = await import("../dataguard/workspace_assets/file_preview.mjs");
  const totals = {currency:"RUB", inflow_delta:"25000", outflow_delta:"25000", net_delta:"0"};
  const diff = {matched:1, added:[], removed:["2026-11-02 USD"], total_groups:1, totals:[totals],
    groups:[{...totals, period:"2026-11-01", rows_before:1, rows_after:2}]};
  const text = cashflowLines(diff).join(" ");
  assert.match(text, /поступления \+25 000.*выплаты \+25 000.*чистый поток 0/i);
  assert.match(text, /2026-11-02 USD/);
  assert.match(text, /1 → 2/);
  assert.match(cashflowLines({errors_before:1, errors_after:0}).join(" "), /1 → 0/);
});

test("cashflow errors explain exactly which checks failed", async () => {
  const {cashflowLines} = await import("../dataguard/workspace_assets/file_preview.mjs");
  const text = cashflowLines({errors_before:0, errors_after:1, reasons_before:{}, reasons_after:{balance:1}}).join(" ");
  assert.match(text, /Расхождение остатков · 0 → 1/);
  assert.doesNotMatch(text, /пересечение/);
});

test("journal comparison warns about account aggregation and changed posting at constant total", async () => {
  const {journalLines} = await import("../dataguard/workspace_assets/file_preview.mjs");
  const base = {dated:true, matched:1, changed:0, added:0, removed:0, added_dates:[], removed_dates:[], groups:[]};
  assert.match(journalLines({...base, basis:"accounts"}).join(" "), /Нет номера документа/);
  const line = {line:"1", debit_account:"26", credit_account:"60", debit:"500", credit:"500"};
  const group = {date:"2026-11-30", currency:"RUB", document:"001", action:"changed", delta:"0",
    turnover_before:"500", turnover_after:"500", before:[line], after:[{...line, debit_account:"20"}]};
  const text = journalLines({...base, basis:"documents", changed:1, groups:[group]}).join(" ");
  assert.match(text, /001/);
  assert.match(text, /Дт 26.*Кт 60/);
  assert.match(text, /Дт 20.*Кт 60/);
  assert.match(journalLines({basis:"unavailable"}).join(" "), /дат/);
});

test("journal preview explains unmatched dates and inconsistent currencies", async () => {
  const {journalLines} = await import("../dataguard/workspace_assets/file_preview.mjs");
  const diff = {basis:"accounts", dated:true, shared_dates:0, added_dates:["2026-12-01"],
    removed_dates:["2026-11-30"], added_date_count:1, removed_date_count:20, groups:[]};
  assert.match(journalLines(diff).join(" "), /Пропавшие даты · 20.*Нет общих дат/);
  assert.match(journalLines({errors_before:{journal_currency:1}, errors_after:{}}).join(" "), /валют.*1 → 0/i);
});

test("repair guidance follows candidate failures and never treats a fixed issue as active", async () => {
  const {repairOptions} = await import("../dataguard/workspace_assets/file_preview.mjs");
  const journal = {errors_after:{journal_duplicate_line:1, journal_balance:1}};
  const tips = repairOptions({journal}).join(" ");
  assert.match(tips, /номер строки/i);
  assert.match(tips, /первичн/i);
  assert.match(tips, /дебет/i);
  assert.deepEqual(repairOptions({journal:{errors_before:journal.errors_after, errors_after:{}}}), []);
  assert.match(repairOptions({cashflow:{reasons_after:{balance:1}}}).join(" "), /выписк/i);
  assert.match(repairOptions({cashflow:{reasons_after:{overlap:1}}}).join(" "), /месячн/i);
  for (const sheet of [{sales:{errors_after:1}}, {budget:{excluded_after:1}}, {debt:{excluded_after:2}}]) {
    assert.ok(repairOptions(sheet).length);
  }
  assert.deepEqual(repairOptions({}), []);
});

test("repair is a separate explicit choice and never the default", async () => {
  const dialog = new EventTarget();
  dialog.showModal = () => { dialog.returnValue = "repair"; dialog.dispatchEvent(new Event("close")); };
  assert.equal(await confirmPreview(dialog, true), "repair");
  assert.equal(await confirmPreview(dialog, false), false);
});

test("conflicting posting numbers show evidence for manual review without renumbering", async () => {
  const {journalLines} = await import("../dataguard/workspace_assets/file_preview.mjs");
  const e = {line:"01", debit_account:"26", credit_account:"60", debit:"40000", credit:"40000", count:1};
  const text = journalLines({errors_before:{}, errors_after:{journal_duplicate_line:1}, manual_review:true,
    conflict_count:1, conflicts:[{date:"2026-11-30", currency:"RUB", document:"001", line:"01",
      differences:["debit_account"], missing_lines:["02"], postings:[e, {...e, debit_account:"44"}]}]}).join(" ");
  assert.match(text, /001.*01/);
  assert.match(text, /Дт 26.*Дт 44/);
  assert.match(text, /счёт дебета/i);
  assert.match(text, /вручную/i);
  assert.match(text, /02/);
});

test("cashflow currency confirmation distinguishes default RUB from header evidence", async () => {
  const {currencyOffer} = await import("../dataguard/workspace_assets/file_preview.mjs");
  const repair = {currency:"RUB", basis:"default", filled:2};
  const rub = currencyOffer(repair);
  assert.match(rub.button, /RUB/);
  assert.match(rub.explanation, /по умолчанию/);
  assert.match(rub.explanation, /2/);
  assert.match(rub.explanation, /без конвертации/i);
  const usd = currencyOffer({...repair, currency:"USD", basis:"headers"});
  assert.match(usd.button, /USD/);
  assert.match(usd.explanation, /заголовк/i);
  assert.doesNotMatch(usd.explanation, /по умолчанию/);
});
