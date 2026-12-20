import test from "node:test";
import assert from "node:assert/strict";
import { previewLines, confirmPreview } from "../dataguard/workspace_assets/file_preview.mjs";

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
