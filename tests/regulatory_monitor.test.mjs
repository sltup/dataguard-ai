import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setupRegulatory, publicSource } from "../dataguard/workspace_assets/regulatory_monitor.mjs";
import { reading } from "../dataguard/workspace_assets/custom_rules.mjs";
import { incidentCategory } from "../dataguard/workspace_assets/monitor_dashboard.mjs";
const html=readFileSync(new URL("../dataguard/workspace_assets/index.html",import.meta.url),"utf8");
const doc="https://www.cbr.ru/Queries/XsltBlock/File/105012/-1/2563#page=49";
const key="cbr:universal:Н6";
const cards=[{key,authority:"cbr",scope:"universal",group:"Универсальная лицензия",
  kind:"threshold",expression:"Н6 ≤25%",title:"Риск на заёмщика",document:"220-И",clause:"5.10",
  url:doc,review:"Сверьте исключения",fields:["entity_id","date","unit","Н6"],organizations:[],
  valid_from:"2026-01-01",valid_to:"2026-12-19"}];
const answer={scope:"Универсальная лицензия",summary:"ЦБ РФ",token:"alpha",
  method:{limits:["Контур"],source:{locator:"220-И",url:doc},revision:"abc"},
  result:{status:"breach",detail:"Выход за порог.",signals:["cbr_threshold"],
    checks:[{value_pct:"26",margin_pp:"-1",formula:"Н6 ≤25%"}]}};
function setup(reply){
  const node=()=>({value:"",children:[],textContent:"",hidden:false,open:false,disabled:false,
    setAttribute(k,v){this[k]=String(v);},removeAttribute(k){delete this[k];},
    replaceChildren(...kids){this.children=kids;this.value=kids[0]?.value??"";},append(...kids){this.children.push(...kids);},
    reportValidity(){return true;}});
  let tags=Object.fromEntries([...html.matchAll(/id="reg-([^"]+)"/g)].map(([,id])=>[id,node()]));
  const view={createElement:()=>node(),getElementById:id=>tags[id.replace("reg-","")]};
  let source={id:4,table:"report",note:"private"};
  let calls=[];
  const api=async(path,payload)=>{
    calls.push([path,payload]);
    if(path==="rules/confirm")return {enabled:true};
    return payload?reply():cards;
  };
  const editor=setupRegulatory({view,source:()=>source,perform:f=>f(),refresh:()=>{},api});
  async function preview(){
    tags.editor.open=true;tags.editor.hidden=false;await tags.editor.ontoggle();
    tags.cbr.onclick();
    tags.scope.value="universal";tags.scope.oninput();
    tags.key.value=key;tags.key.oninput();
    tags.day.value="2026-03-31";tags.day.oninput();
    return tags.preview.onclick();
  }
  return {tags,preview,calls,editor,swap:()=>{source={id:5,table:"report"};}};
}
test("a dated public rule becomes a monitor only after a separate approval",async()=>{
  const {preview,tags:t,calls}=setup(()=>answer);
  await preview();
  assert.equal(t.reference.href,doc);
  assert.equal(t.confirm.disabled,false);
  assert.deepEqual(calls.at(-1),["rules/regulatory",{id:4,table:"report",key,day:"2026-03-31"}]);
  t.interval.value="60";await t.confirm.onclick();
  assert.deepEqual(calls.at(-1),["rules/confirm",{token:"alpha",confirmed:true,boundary_ok:true,
    replace_method:false,interval_seconds:60}]);
  assert.ok(t.confirm.disabled);
});
test("an edited day, another owner input, an incomplete result or a late preview invalidate approval",async()=>{
  const a=setup(()=>answer);
  await a.preview();a.tags.day.oninput();await a.tags.confirm.onclick();
  assert.ok(a.tags.confirm.disabled);
  assert.equal(a.calls.length,2);
  const b=setup(()=>answer);
  await b.preview();b.swap();await b.tags.confirm.onclick();
  assert.equal(b.calls.length,2);
  const c=setup(()=>({...answer,token:null}));
  await c.preview();assert.ok(c.tags.confirm.disabled);
  let deliver;
  const d=setup(()=>new Promise(r=>{deliver=r;}));
  const pending=d.preview();
  while(!deliver)await new Promise(r=>setImmediate(r));
  d.editor.reset();deliver(answer);await pending;
  assert.ok(d.tags.confirm.disabled);assert.ok(d.tags.result.hidden);
});
test("restrict active URLs and distinguish Basel from CBR",()=>{
  assert.equal(publicSource(doc),doc);
  for(const url of ["https://www.bis.org.evil/","javascript:alert(1)","https://u@cbr.ru/","http://cbr.ru"])
    assert.equal(publicSource(url),null);
  assert.match(incidentCategory("basel_advisory:id"),/Basel/);
  assert.match(incidentCategory("cbr_threshold:id"),/ЦБ/);
  assert.doesNotMatch(reading({form:"regulatory",status:"breach"}),/Нарушение/);
  assert.match(reading({method:{authority:"minfin"},status:"review"}),/сверка/);
});
