import test from "node:test";
import assert from "node:assert/strict";
import { problem, explanation, rowCount } from "../dataguard/workspace_assets/sheet_guide.mjs";

test("Russian row counts remain readable for both single reference entries and larger reports",()=>{
  assert.deepEqual([0,1,2,5,11,14,21,24,91,112].map(rowCount),
    ["0 строк","1 строка","2 строки","5 строк","11 строк","14 строк","21 строка","24 строки","91 строка","112 строк"]);
});

test("reject empty, oversize, macros, archives and old Excel extensions before transmitting anything",()=>{
  for (const ext of ["XLSX","csv","json","xml","ndjson","jsonl"]) assert.equal(problem({name:"x."+ext,size:8*1024*1024}),"");
  for (const ext of ["XLS","xlsm","exe","pdf","rar","zip","csv.bak","ods","xlsx/secret.csv"])
    assert.ok(problem({name:"private-label."+ext,size:22}));
  assert.match(problem({name:"secret.csv",size:9*1024*1024}),/8/);
  assert.match(problem({name:"empty.csv",size:0}),/пуст/i);
  assert.doesNotMatch(problem({name:"private-label.xlsm",size:1}),/private-label/);
});
test("distinguish supporting registers, usable data with errors, basic and full history",()=>{
  const ready={status:"ready",date:"Дата",keys:["Договор","Строка"],missing_history:["recorded_at"]};
  assert.match(explanation(ready).join(" "),/Базовый стандарт выполнен.*Договор.*Строка.*recorded_at/);
  assert.match(explanation({...ready,history:true,missing_history:[]}).join(" "),/истори/i);
  assert.match(explanation({...ready,status:"missing",date:null,keys:[]}).join(" "),/Вспомогательная таблица.*дат.*ключ/);
  assert.match(explanation({...ready,status:"review",duplicates:17,incomplete_keys:4,invalid_dates:8}).join(" "),/8.*4.*17/);
});
