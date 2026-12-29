import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setupReportMap, sheetOptions, formulaText, safeLink } from "../dataguard/workspace_assets/report_map.mjs";
const html=readFileSync(new URL("../dataguard/workspace_assets/index.html",import.meta.url),"utf8");
const day="2025-12-31";
const book={id:5,label:"<b>Отчёт</b>",engine:"duckdb",project:"Финансы",revision:"private",sheets:[
  {table:"А",headers:["entity_id","date","r2100"]},{table:"Б",headers:["entity_id","date","r2110"]}]};
const books=[book,{...book,id:6,project:"Соседи"},{id:7,engine:"impala",project:"Финансы",host:"never"}];
const payload={standard:"rsbu",day,organization:"commercial",sources:[{id:5,table:"А"},{id:5,table:"Б"}]};
const snapshot="f".repeat(64),as_of="2026-03-01T10:00:00+00:00";
function node(tag){
  return {tag,value:"",children:[],textContent:"",hidden:false,disabled:false,checked:false,
    setAttribute(k,v){this[k]=String(v);},append(...a){this.children.push(...a);},
    replaceChildren(...a){this.children=a;this.value=a[0]?.value??"";},reportValidity(){return true;}};
}
function content(n){return typeof n==="string"?n:n.textContent+" "+n.children.map(content).join(" ");}
function response(value){
  return {snapshot,as_of,standard:"rsbu",day,coverage:{metrics:2,groups:3,joined:2,duplicates:0,conflicts:0},
    sources:[{index:1,rows:3},{index:2,rows:2}],metrics:[
      {key:"r2100",label:"Чистый <итог>",sources:[1],calculated_by:["x"],used_by:[],related:[],numeric:3,empty:0,other:0},
      {key:"r2110",label:"Продажи",sources:[2],calculated_by:[],used_by:["x"],related:[],numeric:2,empty:0,other:0}],
    checks:[{key:"x",title:"Связь",inputs:["r2110","r2120"],target:"r2100",source:"javascript:alert(1)",absent:["r2120"]}],
    discovery:{tested:0},insights:[{id:"entry",kind:"offset",levels:3,components:["r2100"],leaves:["r2110","r2120"],
       target:"r2300",title:"Погашение",observations:1,review:"Сверьте обе строки",sources:[1,2]}],
    next_offset:value===undefined?null:1,rows:value===undefined?[]:[
      {dimensions:{entity_id:value},values:{r2100:"170",r2110:"120"},origins:{r2100:1,r2110:2},duplicates:[],
       evidence:{entry:{reported:"80",from_inputs:"80",cancelled:"45",components:{r2100:"45",r2200:"-45"}}}}]};
}
function build(run){
  let requests=[];
  const controls=Object.fromEntries([...html.matchAll(/id="map-([^"]+)"/g)].map(([,id])=>[id,node(id)]));
  const view={createElement:node,getElementById:key=>controls[key.replace("map-","")]};
  const api=async(path,payload)=>{
    requests.push([path,payload]);
    if (path==="rules/finance-map-fields") return {fields:{r2100:"Итог",entity_id:"Организация"}};
    assert.equal(path,"rules/finance-map");
    return run?run(payload):response(payload.include_rows?"<img>":undefined);
  };
  const editor=setupReportMap({view,api,imported:async()=>{}});
  editor.sources(books);
  const c=controls;
  function pick(){
    c.project.value="Финансы";
    c.project.onchange();
    const inputs=c.sheets.children.map(x=>x.children[0]);
    assert.equal(inputs.length,2);
    for(const input of inputs){input.checked=true;input.onchange();}
    c.day.value=day;c.standard.value="rsbu";c.org.value="commercial";
  }
  return {editor,c,requests,pick};
}

test("only explicit sheets of a single project are selectable, without credential-bearing profiles",()=>{
  const ready=sheetOptions(books,"Финансы");
  assert.deepEqual(ready.map(x=>[x.id,x.table]),[[5,"А"],[5,"Б"]]);
  assert.doesNotMatch(JSON.stringify(ready),/private|never/);
  assert.equal(sheetOptions(books,"Соседи").length,2);
  assert.equal(sheetOptions(books,"Все проекты").length,0);
  assert.equal(safeLink("https://www.consultant.ru/document/"),"https://www.consultant.ru/document/");
  for(const url of ["https://www.consultant.ru@evil.invalid","http://www.consultant.ru","javascript:alert(1)","https://evil.invalid"])
    assert.equal(safeLink(url),null);
  const expensive={expression:"A × B × (1 − C)",inputs:["s1:ACCRUAL","s2:BRAVO","s3:COST"]};
  assert.equal(formulaText(expensive),"s1:ACCRUAL × s2:BRAVO × (1 − s3:COST)");
});

test("linked metric gives the distribution of outcomes without private amounts",async()=>{
  const data=response();
  Object.assign(data.checks[0],{within:18,different:3,missing:2,review:5,rounding:1});
  const {c,pick}=build(()=>data);
  pick();
  await c.run.onclick();
  assert.match(content(c.metrics),/Совпало 18 · расхождений 3 · возможных округлений 1 · неполных 2 · на сверку 5/);
});

test("no auto-preview, no free text or credentials in the request, private traces require a click",async()=>{
  const {editor,c,requests,pick}=build();
  pick();
  assert.equal(requests.length,0);
  await c.run.onclick();
  assert.deepEqual(requests,[["rules/finance-map",payload]]);
  assert.match(content(c.insights),/Погашение/);
  assert.match(content(c.metrics),/r2120/);
  assert.doesNotMatch(content(c.insights),/45/);
  await c.show.onclick();
  assert.deepEqual(requests[1],["rules/finance-map",{...payload,as_of,snapshot,include_rows:true,limit:1,offset:0}]);
  assert.match(content(c.row),/<img>/);
  assert.match(content(c.row),/45/);
  await c.next.onclick();
  assert.equal(requests.at(-1)[1].offset,1);
  c.hide.onclick();
  assert.doesNotMatch(content(c.row),/<img>/);
  c.find.value="2110";c.find.oninput();
  assert.match(content(c.metrics),/Продажи/);
  c.day.oninput();
  assert.equal(c.insights.children.length,0);
  assert.equal(c.metrics.children.length,0);
  editor.clear();
  assert.equal(c.sheets.children.length,0);
});

test("late pages are discarded when a workbook changes or the session ends",async()=>{
  let done;
  const {editor,c,pick}=build(q=>q.include_rows?new Promise(resolve=>{done=resolve;}):response());
  for(const update of [()=>editor.sources([{...book,revision:"2"}]),()=>editor.clear()]){
    pick();
    await c.run.onclick();
    const pending=c.show.onclick();
    update();
    done(response("sensitive-cell"));
    await pending;
    assert.doesNotMatch(content(c.row),/sensitive-cell/);
    assert.equal(c.insights.children.length,0);
  }
  const code=readFileSync(new URL("../dataguard/workspace_assets/report_map.mjs",import.meta.url),"utf8");
  assert.doesNotMatch(code,/innerHTML|outerHTML|insertAdjacentHTML|localStorage|sessionStorage|fetch\(|eval\(/);
});
