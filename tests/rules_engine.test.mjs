import test from "node:test";
import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {existsSync} from "node:fs";
import {createSearch} from "../dataguard/workspace_assets/rules_engine.mjs";
import * as engine from "../dataguard/workspace_assets/rules_engine.mjs";
import {createHash} from "node:crypto";

const python=existsSync(".venv/bin/python")?".venv/bin/python":"python";
const data=JSON.parse(execFileSync(python,["-c",
  "from dataguard.casebook import explorer; import json; print(json.dumps(explorer(),ensure_ascii=False))"],{maxBuffer:5e6}));
const find=createSearch(data);

test("offline CSV pairs match the tested UTF-8 files exactly, including order and negative amounts",()=>{
  const hashes=JSON.parse(execFileSync(python,["-c",
    "from dataguard.control_examples import *; import hashlib; print(json.dumps({s.number+v:hashlib.sha256(spreadsheet([getattr(s,v)])).hexdigest() for s in scenarios() for v in ('normal','changed')}))"]));
  const samples=Object.values(data.rules).flatMap(r=>r.examples);
  assert.equal(samples.length,222);
  for(const s of samples)for(const v of ["normal","changed"]){
    const body=engine.exampleCSV(s,v);
    assert.equal(createHash("sha256").update(body).digest("hex"),hashes[s.number+v]);
  }
  const s=samples[0];
  for (const cell of ["=1+1"," +42","@demo","\t-PAY","x\r\ny"])
    assert.throws(()=>engine.exampleCSV({...s,after:cell},"changed"));
  assert.throws(()=>engine.exampleCSV(s,"other"));
});

test("offline view shows every property, genuine examples, synthetic fallbacks and no implicit ratings",()=>{
  assert.equal(find("").length,72);
  assert.equal(find("").flatMap(h=>h.cases).length,206);
  assert.equal(find("")[0].id,"balance.identity");
  assert.equal(data.properties["balance.identity"].number,"01");
  assert.equal(data.rules[find("")[0].cases[0]].sample.observation.name.includes("МТС"),true);
  assert.equal(find("019273654")[0],undefined);
  assert.equal(find("марсоходы и телескопы").length,0);
});

test("offline directory separates financial regimes and homonymous IAS and IFRS numbers",()=>{
  assert.equal(find("IAS 7 cash flows")[0]?.id,"reporting.cash_flow");
  assert.equal(find("IFRS 7")[0]?.id,"reporting.loss_allowance");
  assert.equal(find("IAS7 para 46")[0]?.id,"reporting.cash_composition");
  assert.equal(find("МСФО 7").length,3);
  assert.deepEqual(find("ПБУ 8/2011"),[]);
  assert.deepEqual(find("IFRS 7","minfin","","rsbu"),[]);
  assert.equal(find("ФСБУ 5/2019").length,2);
  for(const item of Object.values(data.rules).filter(x=>x.kind==="reporting")){
    assert.ok(item.order_url.startsWith("https://"));
  }
  assert.equal(find("МСФО (IAS) 7 пункт 45")[0]?.id,"reporting.cash_composition");
  assert.deepEqual(find("МСФО (IFRS) 77"),[]);
  assert.equal(find("","minfin","2025-12-31","ifrs_ru").flatMap(x=>x.cases).length,8);
  assert.deepEqual(find("","minfin","2025-06-30","ifrs_ru"),[]);
  for (const [q,s] of [["МФСО запасы","ifrs_ru"],["РСБУ запасы","rsbu"]]){
    const matches=find(q);
    assert.ok(matches.length);
    assert.ok(matches.flatMap(x=>x.cases).every(k=>data.rules[k].standard===s));
  }
});

test("offline learned search keeps noisy references and explicit constraints",()=>{
  for (const [q,n] of [["5 96-П","596-П"],["220- И","220-И"],["596-Пначало другого предложения","596-П"]]) {
    const matches=find(q);
    assert.ok(matches.length,q);
    assert.ok(matches.flatMap(h=>h.cases).every(k=>data.rules[k].document.startsWith(n)),q);
  }
  assert.equal(find("Н2 по 2 20-И")[0].id,"cbr.instant");
  assert.equal(find("Н2 по 5 96-П").length,0);
  assert.equal(find("Н2","basel").length,0);
  assert.equal(find("актиав и пасива")[0].id,"balance.identity");
  assert.equal(find("валвая прибыл")[0].id,"profits.gross");
  assert.equal(find("1600 1700")[0].id,"balance.identity");
  assert.equal(find("нчсф")[0].id,"cbr.stable");
  assert.equal(find("H20_2")[0].id,"cbr.core");
  assert.equal(find("Н199").length,0);
  assert.equal(find("","minfin","2026-01-01").flatMap(h=>h.cases).length,61);
  assert.equal(find("","minfin","2026-01-02").length,0);
  assert.equal(find("","fns","2026-12-31").flatMap(h=>h.cases).length,41);
});

test("number of a metric is outside a noisy act reference",()=>{
  assert.equal(find("Н2 220-И")[0].id,"cbr.instant");
  assert.equal(find("Н29 5 96-П")[0].id,"cbr.stable");
  assert.equal(find("Н29 220-И").length,0);
});
