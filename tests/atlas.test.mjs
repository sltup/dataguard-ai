import test from "node:test";
import assert from "node:assert/strict";
import { overview, branches, dependencyScene, ticketScene, eligible, periodText, trusted, atlasClient } from "../dataguard/workspace_assets/atlas.mjs";

const props={
  capital:{title:"Собственные средства",section:"Банковские показатели ЦБ РФ",statement:"Сверить нижнюю границу"},
  profit:{title:"Итог периода",section:"Прибыль",statement:"Сумма статей"},
  benchmark:{title:"Ориентир",section:"Basel",statement:"Для сравнения"}};
const rule=(property_id,authority,fields,overrides={})=>({property_id,authority,fields,
  title:"Проверка "+fields[0],label:fields[0],scope:authority,scope_label:"Периметр",document:"220-И",
  clause:"1.2",valid_from:"2026-01-01",valid_to:"2027-01-01",examples:[{number:"01.01"}],
  before:[],after:[],...overrides});
const catalog={properties:props,rules:{
 c:rule("capital","cbr",["Н1.0"]),x:rule("benchmark","basel",["Н1.0"],{document:"RBC"}),
 a:rule("profit","minfin",["2100","2110","2120"],{after:["b"],standard:"rsbu"}),
 b:rule("profit","minfin",["2200","2100"],{before:["a"],after:["d"],standard:"rsbu"}),
 d:rule("profit","minfin",["2300","2200"],{before:["b"],standard:"rsbu"}),
 e:rule("profit","minfin",["2200","2100"],{standard:"ifrs_ru"})}};

function graphOK({nodes,edges}){
  assert.equal(nodes.length,new Set(nodes.map(n=>n.id)).size);
  for(const [a,b] of edges) for(const key of [a,b]) assert.ok(nodes.some(n=>n.id===key));
  for (const [i,n] of nodes.entries()) for(const m of nodes.slice(i+1))
    assert.ok(n.x+n.w<=m.x||n.y+n.h<=m.y||m.x+m.w<=n.x||m.y+m.h<=n.y);
}

test("all visible sections are linked to their authorities with the Russian regulator before Basel",()=>{
  const keys=eligible(catalog,{});
  assert.equal(keys.length,6);
  const scene=overview(catalog,keys);
  graphOK(scene);
  const authorities=scene.nodes.filter(n=>n.kind==="authority");
  assert.deepEqual(authorities.map(a=>a.authority),["cbr","minfin","basel"]);
  assert.equal(authorities.reduce((n,a)=>n+a.count,0),6);
  assert.equal(scene.nodes.filter(n=>n.kind==="section").length,3);
  assert.deepEqual(eligible(catalog,{authority:"minfin",standard:"ifrs_ru"}),["e"]);
  assert.deepEqual(eligible(catalog,{authority:"basel",standard:"rsbu"}),[]);
  assert.deepEqual(eligible(catalog,{query:"2 20- И",authority:"cbr"}),["c"]);
  assert.deepEqual(eligible(catalog,{query:"не бывает",ranked:["c","e"],standard:"ifrs_ru"}),["e"]);
  assert.deepEqual(eligible(catalog,{query:"ХХХ-невозможно"}),[]);
});

test("derivations follow directed, visible graph edges and preserve branch boundaries",()=>{
  const all=eligible(catalog,{});
  const flow=dependencyScene(catalog,all,"b");
  graphOK(flow);
  assert.deepEqual(flow.nodes.map(n=>n.key).sort(),["a","b","d"]);
  const items=dependencyScene(catalog,["a","b"],"b").nodes;
  assert.equal(items.length,2);
  assert.deepEqual(dependencyScene(catalog,all,"c").nodes.map(n=>n.key),["c"]);
  const loop=structuredClone(catalog);loop.rules.d.after=["a"];loop.rules.a.before=["d"];
  graphOK(dependencyScene(loop,all,"b"));
});
test("all variants remain reachable through paginated branches including the last one",()=>{
  const rules=Object.fromEntries(Array.from({length:21},(_,i)=>["v"+i,rule("profit","minfin",[String(i)])]));
  const keys=Object.keys(rules),found=new Set();
  for(const key of keys){
    const focused=branches({properties:props,rules},keys,key);
    graphOK(focused);
    const variants=focused.nodes.filter(n=>n.kind==="variant");
    assert.ok(variants.length<=6);
    assert.ok(variants.some(n=>n.key===key));
    variants.forEach(n=>found.add(n.key));
    assert.ok(focused.nodes.find(n=>n.kind==="source"));
    assert.ok(focused.nodes.find(n=>n.kind==="fields"));
  }
  assert.equal(found.size,21);
});
test("support tickets show only anonymous constraints and cannot fabricate a document link",()=>{
  const flow=ticketScene({day:"2026-01-01",conditions:["X1 > порог скрыт","X2 > порог скрыт","X1 + X2 <= порог скрыт"],reason:"joint_conflict",
    document:"secret",private:"secret",connection_id:19,rules:["secret"]});
  graphOK(flow);
  assert.doesNotMatch(JSON.stringify(flow),/secret|connection_id|cbr|basel/);
  assert.equal(flow.nodes.filter(n=>n.kind==="condition").length,3);
});
test("the upper bound is exclusive and all external references are strictly allowlisted",()=>{
  assert.equal(periodText(catalog.rules.c),"01.01.2026 – 31.12.2026");
  for(const url of ["https://www.bis.org/basel/","https://www.cbr.ru/read","https://legalacts.ru/1"])
    assert.equal(trusted(url),url);
  for(const url of ["javascript:alert(1)","https://www.bis.org@other.invalid/","http://www.cbr.ru/","https://legalacts.ru.invalid","https://www.cbr.ru:444/","//www.cbr.ru/"])
    assert.equal(trusted(url),null);
});
test("a late case response cannot be displayed after a change of account, slice or permission",async()=>{
  let send,stored=[];
  const gate=atlasClient(async()=>new Promise(resolve=>send=resolve),()=>stored.push("denied"));
  const old=gate.request("probe","support/atlas/probe",{key:"a"},x=>stored.push(x));
  gate.clear();
  send("stale");
  await old;
  assert.deepEqual(stored,[]);
  const current=gate.request("doc","support/atlas",undefined,x=>stored.push(x));
  send("ok");
  await current;assert.deepEqual(stored,["ok"]);
});
