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

test("internal checks and their archive describe a calculation difference without a regulatory verdict",()=>{
  for (const context of [{form:"internal"},{method:{revision:"v1"}}]) {
    assert.match(reading({...context,status:"pass"}),/Расчёт подтверждён/);
    assert.match(reading({...context,status:"breach"}),/Расхождение в расчёте/);
    assert.match(reading({...context,status:"unknown"}),/Расчёт не подтверждён/);
    assert.doesNotMatch(reading({...context,status:"breach"}),/нарушение/i);
  }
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

function cashForm() {
  const events = {};
  const elements = {message: {files: [], value: "", addEventListener(name, fn) { events[name]=fn; }},
    compare: {disabled:false}};
  const result = {textContent:""};
  const form = {elements, addEventListener(name, fn) {events[name]=fn;}};
  function pick(bytes, size = bytes.length) {
    elements.message.files = [{name: "PRIVATE.xml", size, arrayBuffer: async () => Uint8Array.from(bytes).buffer}];
    elements.message.value = "PRIVATE.xml";
    events.change();
  }
  return {form, result, pick, submit: () => events.submit({preventDefault(){}})};
}

test("cash form sends only bytes after explicit click and labels a match as format only", async () => {
  const {setupCashXML} = await import("../dataguard/workspace_assets/custom_rules.mjs");
  const f=cashForm(), calls=[];
  const pane=setupCashXML(f.form,f.result,async (path, body) => {
    calls.push([path,body]);return {status:"format_match",schema:"RequestRecDepCash"};
  });
  pane.setAccount("demo");
  f.pick([60,62]);
  assert.equal(calls.length,0);
  await f.submit();
  assert.deepEqual(calls,[["rules/cash-xml",{data:"PD4="}]]);
  assert.match(f.result.textContent,/заявк/i);
  assert.match(f.result.textContent,/XSD/);
  assert.doesNotMatch(f.result.textContent,/PRIVATE|нарушений нет|операция разрешена/);
  assert.equal(f.form.elements.message.value,"");
  f.pick([],524289);
  await f.submit();
  assert.equal(calls.length,1);
  assert.match(f.result.textContent,/512/);
});

test("clearing or changing the cash file suppresses late replies even across logins", async () => {
  const {setupCashXML} = await import("../dataguard/workspace_assets/custom_rules.mjs");
  const f=cashForm();
  let resolve,signal;
  const pane=setupCashXML(f.form,f.result,async (_,body,s) => {
    signal=s;return new Promise(done=>{resolve=done;});
  });
  pane.setAccount("demo");
  f.pick([60,62]);
  const first=f.submit();
  await new Promise(done=>setImmediate(done));
  pane.setAccount(null);
  pane.setAccount("another");
  assert.equal(signal.aborted,true);
  resolve({status:"format_review",findings:[{message:"OLD"}]});
  await first;
  assert.equal(f.result.textContent,"");
  assert.equal(f.form.elements.message.value,"");
  f.pick([60,62]);
  const next=f.submit();
  await new Promise(done=>setImmediate(done));
  resolve({status:"format_review",schema:"NoticeRecDepCash",findings:[{message:"Сверьте CtrlCode."}]});
  await next;
  assert.match(f.result.textContent,/CtrlCode/);
  assert.match(f.result.textContent,/свер/i);
  f.pick([60,63]);
  assert.equal(f.result.textContent,"");
  const last=f.submit();
  pane.setAccount(null);
  await last;
  assert.equal(f.result.textContent,"");
});

test("comparison choices follow the edition and organization with no fallback to another form", async () => {
  const {statementOptions} = await import("../dataguard/workspace_assets/custom_rules.mjs");
  const cards=[
    {key:"profit.loss",organization:"commercial",since:2020,until:2024},
    {key:"profit.signed",organization:"commercial",since:2025,until:2026},
    {key:"funds.movement",organization:"nonprofit",since:2020,until:2026}
  ];
  assert.deepEqual(statementOptions(cards,"commercial","2024-12-31"),[cards[0]]);
  assert.deepEqual(statementOptions(cards,"commercial","2025-12-31"),[cards[1]]);
  assert.deepEqual(statementOptions(cards,"nonprofit","2025-12-31"),[cards[2]]);
  for (const [org,stamp] of [["commercial","2025-03-31"],["commercial","2027-12-31"],
      ["","2025-12-31"],["commercial",""],["autonomous","2024-12-31"]]) {
    assert.deepEqual(statementOptions(cards,org,stamp),[]);
  }
});

test("example CSV demonstrates matching, rounding and a separate difference with paired adjacent years", async () => {
  const {statementCSV} = await import("../dataguard/workspace_assets/custom_rules.mjs");
  const card={organization:"commercial",since:2020,until:2026,key:"cash.continuity",formula:"4450 ↔ 4500 (пред. год)",
    previous:true,example:[
      {entity_id:"demo",date:"2025-12-31",unit:"thousands",currency:"RUB",r4450:930},
      {entity_id:"demo",date:"2024-12-31",unit:"thousands",currency:"RUB",r4500:930}
    ]};
  const csv=statementCSV(card,"2026-12-31");
  const rows=csv.replace(/^\uFEFF/,"").trim().split(/\r?\n/);
  assert.equal(rows[0],"entity_id;date;unit;currency;r4450;r4500");
  assert.equal(rows.length,7);
  for (let i=0;i<3;i++) {
    assert.equal(rows[i*2+1],"demo-"+(i+1)+";2026-12-31;thousands;RUB;"+[930,931,934][i]+";");
    assert.equal(rows[i*2+2],"demo-"+(i+1)+";2025-12-31;thousands;RUB;;930");
  }
  assert.equal(card.example[0].r4450,930);
  assert.throws(()=>statementCSV(card,"2026-03-31"));
  for (const change of [{r4450:"=1+1"},{"r4450;foo":3},{r4450:Infinity},{unit:"=bad()"}]) {
    assert.throws(()=>statementCSV({...card,example:[{...card.example[0],...change},card.example[1]]},"2026-12-31"));
  }
});
