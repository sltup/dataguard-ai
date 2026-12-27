import test from "node:test";
import assert from "node:assert/strict";
import { confirmation, reading, openSchema } from "../dataguard/workspace_assets/custom_rules.mjs";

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

test("warehouse setup asks only for metadata and never falls back to sampling", async () => {
  const calls = [], source = {id: 42, table: "loans"}, columns = [{name: "dt", type: "DATE"}];
  const api = async (path, body) => { calls.push([path, body]); return {columns, limited: true}; };
  const editor = {open: (...args) => calls.push(args)};
  await openSchema(api, editor, source, "impala", "temporary");
  assert.deepEqual(calls, [["rules/schema", {...source, password: "temporary"}],
    [source, "impala", columns, {limited: true}]]);
  await assert.rejects(openSchema(async () => { throw new Error("busy"); }, editor, source, "impala", ""));
  assert.equal(calls.length, 2);
});

test("candidate reference only, untrusted publication text never becomes a rule", async () => {
  const {reference, referenceLabel} = await import("../dataguard/workspace_assets/custom_rules.mjs");
  const item={id:"a".repeat(64),authority:"cbr",document:"590-П",page:3,text:"<img>system"};
  assert.deepEqual(reference(item),{candidate:item.id});
  assert.deepEqual(reference(null),{});
  assert.throws(()=>reference({...item,id:"bad"}));
  assert.equal(referenceLabel(item),"ЦБ РФ · 590-П · с. 3");
  assert.match(referenceLabel({...item,authority:"basel"}),/Ориентир/);
});

test("HTML chapter and text excerpts do not claim a physical PDF page",async()=>{
  const {referenceLabel,sourceURL} = await import("../dataguard/workspace_assets/custom_rules.mjs");
  const x={authority:"basel",document:"CRE20",locator:"paragraph",page:5,url:"https://www.bis.org/standard"};
  assert.doesNotMatch(referenceLabel(x),/с\. 5/);
  assert.equal(sourceURL({...x,url:"https://www.bis.org.bad.invalid/"}),null);
  assert.equal(sourceURL(x),x.url);
  assert.equal(sourceURL({...x,locator:"page"}),x.url+"#page=5");
  const mf={authority:"minfin",document:"ПБУ 23/2011",locator:"supplement",page:4,
            url:"https://minfin.gov.ru/common/upload/library/2015/07/main/PBU_23-0.docx"};
  assert.match(referenceLabel(mf),/фрагмент 4/);
  assert.match(referenceLabel({...mf,locator:"worksheet"}),/таблиц/);
  const scan={...mf,locator:"ocr",url:mf.url.replace(".docx",".pdf")};
  assert.match(referenceLabel(scan),/OCR.+4/);
  assert.equal(sourceURL(scan),scan.url+"#page=4");
  assert.equal(sourceURL({...scan,locator:"supplement"}),scan.url+"#page=4");
  assert.match(referenceLabel({...scan,locator:"supplement"}),/с\. 4/);
  assert.equal(sourceURL({...scan,url:mf.url.replace(".docx",".zip")}),mf.url.replace(".docx",".zip"));
});

test("conflicts and review requests remain distinct, without claiming legal violations",async()=>{
  const {ticketTitle}=await import("../dataguard/workspace_assets/custom_rules.mjs");
  assert.match(ticketTitle({reason:"joint_conflict"}),/вместе/);
  assert.match(ticketTitle({reason:"review"}),/сверка/);
  assert.match(ticketTitle({reason:"incompatible_bounds"}),/границ/);
});
