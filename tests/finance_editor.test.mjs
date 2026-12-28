import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setupFinance, publicLink } from "../dataguard/workspace_assets/finance.mjs";

const html=readFileSync(new URL("../dataguard/workspace_assets/index.html",import.meta.url),"utf8");
const day="2025-12-31";
const survey={marked:true,mixed:true,suggested:["rsbu","ifrs_ru"],counts:{rsbu:4,ifrs_ru:2,unknown:0}};
const reference="https://www.consultant.ru/document/cons_doc_LAW_193531/";
const cards=["rsbu","ifrs_ru"].map(standard=>({
  key:standard+".inventory",standard,organization:"commercial",days:[day,"2026-12-31"],document:"Источник",
  title:"Оценка запасов",description:"Наименьшая оценка",clause:"п. 9",order:"Приказ Минфина",reference,
  order_url:"https://minfin.gov.ru/ru/document?id_4=133539",review:"Условия оценки",level:"Объект",
  formula:"carrying_amount = min(cost, nrv)",target:"carrying_amount",scenario:"Склад",
  columns:{carrying_amount:"Балансовая стоимость",cost:"Стоимость",nrv:"Стоимость продажи"},
  example:{carrying_amount:"100",cost:"110",nrv:"100"}
}));
function plan(standard){
  return {token:standard,summary:"Сверка",scope:"Объект",reference,
    result:{detail:"Детали",checks:[{passed:1,failed:1,unknown:0,rounding:1,differences:0,formula:"Оценка"}]}};
}
function node(){
  return {value:"",textContent:"",children:[],dataset:{},disabled:false,hidden:false,open:false,
    setAttribute(k,v){this[k]=String(v);},removeAttribute(k){delete this[k];},
    getAttribute(k){return this[k];},append(...a){this.children.push(...a);},
    replaceChildren(...a){this.children=a;this.value=a[0]?.value??"";},
    add(option){this.append(option);},reportValidity(){return Number(this.value)>=5;}};
}
function editor(override={}){
  const tags=Object.fromEntries([...html.matchAll(/id="finance-([^"]+)"/g)].map(([,id])=>[id,node()]));
  const view={createElement:()=>node(),getElementById:id=>tags[id.replace("finance-","")]};
  const calls=[];
  let current={id:9,table:"report",unused:"never-send"};
  const api=async(path,payload)=>{
    calls.push([path,payload]);
    if (path in override) return override[path](payload);
    switch(path){
      case "rules/finance-scope":return survey;
      case "rules/reporting":return cards;
      case "rules/finance":return plan(payload.standard||"other");
      case "rules/confirm":return {};
      case "rules/statement-links":return [{organization:"commercial",key:"cash.composition",title:"Остатки",since:2020,until:2026,formula:"1250 = 4500",review:"Состав"}];
      default:throw Error(path);
    }
  };
  const ui=setupFinance({view,api,source:()=>current,refresh:async()=>{},perform:task=>task()});
  const open=()=>{tags.editor.hidden=false;tags.editor.open=true;return tags.editor.ontoggle();};
  const input=(key,v)=>{tags[key].value=v;return tags[key].oninput();};
  async function pick(standard){
    await tags[standard].onclick();
    await input("org","commercial");
    await input("form","reporting");
    await input("day",day);
    await input("link",standard+".inventory");
  }
  return {ui,tags,calls,open,input,pick,setSource:v=>{current=v;}};
}
test("a mixed file requires two explicit previews and independent confirmations",async()=>{
  const {tags:t,calls,open,input,pick}=editor();
  await open();
  assert.deepEqual(calls,[["rules/finance-scope",{id:9,table:"report"}]]);
  assert.match(t.scope.textContent,/отдельно/i);
  assert.match(t["rsbu-count"].textContent,/4/);
  assert.match(t["ifrs_ru-count"].textContent,/2/);
  assert.ok(t.confirm.disabled);
  for(const [s,n] of [["rsbu",3600],["ifrs_ru",86400]]){
    await pick(s);
    assert.deepEqual(t.link.children.map(x=>x.value),["",s+".inventory"]);
    assert.equal(t["link-card"].hidden,false);
    assert.match(t["link-code"].textContent,/min/);
    assert.equal(t.order.href,"https://minfin.gov.ru/ru/document?id_4=133539");
    assert.ok(t.columns.children.length>=3);
    await t.preview.onclick();
    assert.deepEqual(calls.at(-1),["rules/finance",{id:9,table:"report",standard:s,form:"reporting",link:s+".inventory",day,organization:"commercial"}]);
    assert.equal(t.confirm.disabled,false);
    t.interval.value=String(n);
    await t.confirm.onclick();
    assert.deepEqual(calls.at(-1),["rules/confirm",{token:s,interval_seconds:n,confirmed:true,boundary_ok:true}]);
    assert.equal(t.confirm.disabled,true);
    await t.confirm.onclick();
  }
  assert.equal(calls.filter(([p])=>p==="rules/confirm").length,2);
  await input("day","2027-12-31");
  assert.ok(t.preview.disabled);
  assert.equal(t.link.children.length,1);
});
test("no consent can cross a source, standard, calendar change or a closed panel",async()=>{
  let send;
  const {ui,tags:t,open,pick,calls,input,setSource}=editor({"rules/finance":()=>new Promise(resolve=>{send=resolve;})});
  await open();
  await pick("rsbu");
  const pending=t.preview.onclick();
  await t.ifrs_ru.onclick();
  send(plan("rsbu"));
  await pending;
  assert.ok(t.result.hidden && t.confirm.disabled);
  await pick("ifrs_ru");
  const preview=t.preview.onclick();
  send(plan("ifrs_ru"));await preview;
  assert.ok(!t.confirm.disabled);
  await input("day","2026-12-31");
  assert.ok(t.result.hidden && t.confirm.disabled);
  await pick("rsbu");
  const later=t.preview.onclick();
  setSource({id:1,table:"other"});
  send(plan("rsbu"));await later;
  assert.ok(t.result.hidden && t.confirm.disabled);
  t.editor.open=false;
  await t.editor.ontoggle();
  ui.reset();
  assert.equal(t.scope.textContent,"");
  assert.equal(t["rsbu-count"].textContent,"");
  assert.ok(!t.reference.href);
  assert.ok(t.result.hidden && t.confirm.disabled);
  assert.equal(calls.filter(([p])=>p==="rules/confirm").length,0);
});
test("an unknown source is not classified automatically, unrecognised values never appear in notices",async()=>{
  const {open,tags:t}=editor({"rules/finance-scope":async()=>({...survey,mixed:false,suggested:["rsbu"],
    counts:{rsbu:4,ifrs_ru:0,unknown:3},raw:"private-value"})});
  await open();
  assert.ok(!t.rsbu.disabled&&t.ifrs_ru.disabled);
  assert.match(t.scope.textContent,/3/);
  assert.doesNotMatch(t.scope.textContent,/private/);
  assert.equal(t.rsbu["aria-pressed"],"false");
  assert.ok(t.confirm.disabled);
  const a=editor({"rules/finance-scope":async()=>{throw Error("private-value");}});
  await a.open();
  assert.ok(a.tags.rsbu.disabled&&a.tags.ifrs_ru.disabled);
  assert.doesNotMatch(a.tags.scope.textContent,/private/);
});
test("unmarked reports allow a manual choice and legacy forms retain the correct API payload",async()=>{
  const {open,tags:t,calls,input}=editor({"rules/finance-scope":async()=>({marked:false,suggested:[],counts:{rsbu:0,ifrs_ru:0,unknown:0}})});
  await open();
  assert.ok(!t.rsbu.disabled&&!t.ifrs_ru.disabled);
  assert.match(t.scope.textContent,/стандарт/i);
  await t.rsbu.onclick();
  await input("org","commercial");await input("day",day);
  await input("form","links");await input("link","cash.composition");await t.preview.onclick();
  assert.equal(calls.at(-1)[1].link,"cash.composition");
  await input("form","balance");await t.preview.onclick();
  assert.deepEqual(calls.at(-1)[1],{id:9,table:"report",day,form:"balance",organization:"commercial",standard:"rsbu"});
  await t.tax.onclick();
  await input("org","commercial");await input("day","2026-03-31");await input("form","vat");
  await t.preview.onclick();
  assert.deepEqual(calls.at(-1)[1],{id:9,table:"report",day:"2026-03-31",form:"vat",organization:"commercial"});
});
test("catalog links have an explicit HTTPS boundary",()=>{
  assert.equal(publicLink(reference),reference);
  for(const url of ["https://www.consultant.ru.other/","https://u@minfin.gov.ru/","javascript:alert(1)",
    "http://minfin.gov.ru/","https://minfin.gov.ru:8443/","https://example.com/","",null]){
    assert.equal(publicLink(url),null);
  }
});
