import test from "node:test";
import assert from "node:assert/strict";
import { suggestKeys, choices, buildPlan, canDock, connect, without, projected, describeRisk, getPreview } from "../dataguard/workspace_assets/mart_studio.mjs";

const rev="3".repeat(64);
const profiles=[
  {id:23,engine:"duckdb",label:"Личные",project:"Тест",revision:rev,host:"private",sheets:[
    {table:"Договоры",headers:["Договор","Отдел","Валюта","Сумма"],rows:6},
    {table:"Платежи",headers:["Договор","Валюта","Оплата"],rows:9}]},
  {id:30,engine:"duckdb",label:"Справочник",project:"Тест",revision:rev,sheets:[{table:"Отделы",headers:["Код отдела","Регион"],rows:3}]},
  {id:31,engine:"duckdb",label:"Другой",project:"Вне проекта",sheets:[{table:"Договоры",headers:[]}]},
  {id:32,engine:"greenplum",label:"Кластер",project:"Тест",sheets:[{table:"Договоры",headers:["Договор"]}]}];
const nodes=choices(profiles,"Тест");
const deal={left:"Договор",right:"Договор"},team={left:"Отдел",right:"Код отдела"};
const edge=(p,c,k)=>({parent:p,child:c,kind:"left",keys:[k],aggregate:[]});

test("node collection is scoped to one project and has no access to connection configuration",()=>{
  assert.equal(nodes.length,3);
  assert.doesNotMatch(JSON.stringify(nodes),/private|Кластер|Вне проекта/);
  assert.deepEqual(choices(profiles,"Другое"),[]);
});
test("puzzle snapping prefers business keys, preserves uncertainty and suppresses generic sums",()=>{
  assert.deepEqual(suggestKeys(nodes[0].headers,nodes[1].headers)[0],deal);
  assert.deepEqual(suggestKeys(nodes[0].headers,nodes[2].headers)[0],team);
  assert.deepEqual(suggestKeys(["contract_id","currency"],["Номер договора","currency"])[0],
    {left:"contract_id",right:"Номер договора"});
  assert.deepEqual(suggestKeys(["date","Валюта","amount","Сумма"],["date","Валюта","amount","Сумма"]),[]);
  assert.deepEqual(suggestKeys(["client_id"],["contract_id"]),[]);
});
test("a pair added from either side or as composite keeps a rooted plan, never two cyclic joins",()=>{
  let links=connect([],1,0,{left:"Договор",right:"Договор"});
  assert.deepEqual(links,[edge(0,1,deal)]);
  links=connect(links,0,1,{left:"Валюта",right:"Валюта"});
  assert.equal(links.length,1);
  assert.equal(links[0].keys.length,2);
  assert.equal(connect(links,0,1,deal)[0].keys.length,2);
  links=connect(links,2,0,{left:"Код отдела",right:"Отдел"});
  assert.deepEqual(links[1],edge(0,2,team));
  assert.equal(canDock(links,1,2),false);
  assert.throws(()=>connect(links,1,2,team));
  const plan=buildPlan(nodes,links);
  assert.deepEqual(plan.sources,[{id:23,revision:rev,table:"Договоры"},{id:23,revision:rev,table:"Платежи"},{id:30,revision:rev,table:"Отделы"}]);
  assert.deepEqual(plan.links,links);
  assert.doesNotMatch(JSON.stringify(plan),/headers|Личные|rows|host|project|Кластер/);
  const a=without(nodes,links,1);
  assert.equal(a.nodes.length,2);
  assert.deepEqual(a.links,[edge(0,1,team)]);
});
test("a later link to the base orients detached components without silent regrouping",()=>{
  const one=edge(1,2,{left:"Валюта",right:"Код отдела"});
  const links=connect([one],0,2,team);
  assert.equal(buildPlan(nodes,links).links[1].parent,2);
  assert.throws(()=>buildPlan(nodes,[one]));
  assert.throws(()=>connect([{...one,aggregate:[{field:"Регион",op:"count"}]}],0,2,team));
});
test("projection respects a chosen aggregate and requires fresh aliases for removed fields",()=>{
  const link={...edge(0,1,deal),aggregate:[{field:"Оплата",op:"sum"},{field:"Оплата",op:"count"}]};
  assert.deepEqual(projected(nodes[1],link),["Договор","Оплата_sum","Оплата_count"]);
  const plan=buildPlan([nodes[0],{...nodes[1],select:["Оплата_sum"],rename:{"Оплата_sum":"Итого"}}],[link]);
  assert.deepEqual(plan.sources[1].select,["Оплата_sum"]);
  assert.deepEqual(plan.sources[1].rename,{"Оплата_sum":"Итого"});
  assert.throws(()=>buildPlan([nodes[0],{...nodes[1],select:["Оплата"]}],[link]));
  assert.match(describeRisk({extra_left:4,extra_right:3,many_many:1}),/обеих/);
  assert.match(describeRisk({extra_left:3,extra_right:0,many_many:0}),/3/);
});
test("late previews after logout or a change cannot repopulate the result",async()=>{
  let resolve,sink=[];
  const request=getPreview({api:()=>new Promise(r=>resolve=r),render:x=>sink.push(x),error:()=>sink.push("error")});
  const first=request.load({x:1});
  request.clear();
  resolve({rows:[["must not appear"]]});
  await first;
  assert.deepEqual(sink,[]);
  const second=request.load({x:2});
  resolve({rows:[]});
  await second;
  assert.deepEqual(sink,[{rows:[]}]);
});
