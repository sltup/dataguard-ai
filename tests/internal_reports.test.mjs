import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setupInternalReports, formatMoney, showStoredMethod } from "../dataguard/workspace_assets/internal_reports.mjs";

const html=readFileSync(new URL("../dataguard/workspace_assets/index.html",import.meta.url),"utf8");
const sheets=["contracts","sales_events","logistics_pool","margin_report"].map(table=>({table}));
const book={id:23,engine:"duckdb",label:"Лист <script>",project:"Отчёты",sheets};
const day="2025-12-31";
const policy={summary:"Расчёт",limits:["Первое ограничение","Второе ограничение"],
  registers:{contracts:"Договоры"},causes:{gross_weight:"Завышенная масса",sales:"База выручки"}};
function response(object="M-01"){
  return {token:"signed",policy,result:{
    status:"breach",total:2,differences:1,incomplete:false,visible_totals:"match",detail:"Найдена разница",
    rows:[{object,entity:"org",version:"close",currency:"RUB",unit:"rubles",reported:"3200.00",expected:"3280.00",
      gap:"-80.00",different:true,causes:["gross_weight","sales"],ambiguous:true,review:"Сверьте массу",visible:true,
      steps:["Шаг расчёта"],components:{logistics:"720.00"},drivers:{gross_kg:"200",net_kg:"160",pool:"1440",allocated:"800"}}]}};
}
function example(){
  return {...response(),synthetic:true,day,version:"fault",case:"margin",xlsx:"UEsDBA==",
    sources:[{table:"contracts",columns:["contract_id"],rows:[{contract_id:"M-01"}]}]};
}
function node(tag){
  return {tag,value:"",children:[],textContent:"",hidden:false,disabled:false,
    setAttribute(k,v){this[k]=String(v);},append(...a){this.children.push(...a);},
    replaceChildren(...a){this.children=a;this.value=a[0]?.value??"";},reportValidity(){return true;}};
}
function text(n){
  return typeof n==="string"?n:n.textContent+" "+n.children.map(text).join(" ");
}
function build(handlers={}){
  const tags=Object.fromEntries([...html.matchAll(/id="internal-([^"]+)"/g)].map(([,id])=>[id,node(id)]));
  const view={createElement:node,getElementById:id=>tags[id.replace("internal-","")]};
  let calls=[],downloads=[],refreshed=0,uploaded=[];
  const api=async(path,payload)=>{
    calls.push([path,payload]);
    if (path in handlers) return handlers[path](payload);
    switch(path){
      case "rules/internal-demo":return {...example(),...payload};
      case "rules/internal":return response("<img onerror=alert(1)>");
      case "excel":return book;
      case "rules/confirm":return {enabled:true};
      default:throw Error("unexpected path");
    }
  };
  const editor=setupInternalReports({view,api,refresh:async()=>refreshed++,
    imported:async id=>{uploaded.push(id);editor.sources([book],id);},download:f=>downloads.push(f)});
  editor.sources([book,{...book,id:24,engine:"greenplum"},{...book,id:25,sheets:sheets.slice(0,3)}]);
  return {tags,calls,downloads,uploaded,editor,refreshed:()=>refreshed};
}

test("the archive labels each code expression and only the pinned evidence URL can be clickable",()=>{
  const parent=node("article");
  function add(host,name,value,style) {
    const item=node(name);
    item.textContent=value||"";
    item.className=style;
    host.append(item);
    return item;
  }
  showStoredMethod(parent,{summary:"Переносы",limits:["Две статьи"],
    formulas:{market_rwa:"0520 + 0755 + 0770",other_rwa:"0630 + 0690 − 0755 − 0770"},
    source:{url:"https://bad.invalid/?leak=never",digest:"a".repeat(64),locator:"F18"}},add);
  const all=item=>[item,...item.children.flatMap(all)];
  const nodes=all(parent);
  assert.equal(nodes.filter(n=>n.tag==="dt").length,2);
  assert.deepEqual(nodes.filter(n=>n.tag==="dd").map(text).map(t=>t.trim()),["0520 + 0755 + 0770","0630 + 0690 − 0755 − 0770"]);
  assert.equal(nodes.some(n=>n.tag==="a"),false);
  assert.doesNotMatch(JSON.stringify(parent),/bad\.invalid|leak=/);
  assert.match(text(parent),/F18/);
});

test("the OV1 evidence link cannot be replaced with a URL from a response",async()=>{
  const {tags}=build({"rules/internal-demo":params=>({...example(),...params,
    policy:{...policy,source:{url:"https://untrusted.invalid/?data=not-public",locator:"RWA OV1"}}})});
  await tags.ov1.onclick();
  assert.doesNotMatch(JSON.stringify(tags.result),/untrusted|not-public/);
});

test("the OV1 comparison shows both editions and keeps the selected one explicit",async()=>{
  const {tags}=build({"rules/internal-demo":params=>({...example(),...params,
    policy:{...policy,mappings:[
      {form:"C 02.00",dates:["2024-09-30","2024-12-31"],selected:false,formulas:{market_rwa:"0520"}},
      {form:"C 02.00.a",dates:["2025-03-31","2025-06-30"],selected:true,formulas:{market_rwa:"0520 + 0755 + 0770"}}
    ]}})});
  await tags.ov1.onclick();
  const report=text(tags.result);
  assert.match(report,/Сумма сходится/);
  assert.match(report,/C 02.00.a · выбрано/);
  assert.doesNotMatch(report,/C 02.00 · выбрано/);
  assert.match(report,/0520 \+ 0755 \+ 0770/);
});

test("the OV1 summary states both directions but never invents a transfer for a method-only error",async()=>{
  const data={...example(),case:"ov1"};
  data.result.total=1;
  const row=data.result.rows[0];
  row.bridge=[{field:"market_rwa",reported:"90",expected:"100",gap:"-10.00"}];
  Object.assign(row,{gap:"-10.00",currency:"EUR"});
  const {tags}=build({"rules/internal-demo":()=>data});
  await tags.ov1.onclick();
  assert.match(text(tags.result),/рыночный риск ниже на 10,00 €, а прочие риски выше/);
  row.gap="0.00";
  await tags.ov1.onclick();
  assert.match(text(tags.result),/разбивке по подходам/);
  assert.doesNotMatch(text(tags.result),/ниже на/);
});

test("all four investigations are lazy and their examples have no side effects",async()=>{
  const {tags,calls,downloads}=build();
  assert.equal(calls.length,0);
  for(const key of ["ov1","credit","treasury","margin"]){
    await tags[key].onclick();
    assert.deepEqual(calls.at(-1),["rules/internal-demo",{case:key,version:"fault"}]);
    assert.equal(tags[key]["aria-pressed"],"true");
    assert.equal(tags.confirm.disabled,true);
  }
  assert.match(text(tags.result),/Завышенная масса/);
  assert.match(text(tags.result),/База выручки/);
  assert.match(text(tags.result),/Сверьте массу/);
  assert.match(text(tags.result),/Шаг расчёта/);
  assert.match(text(tags.result),/неоднознач|несколько|Несколько/);
  assert.match(text(tags.result),/contract_id/);
  assert.match(text(tags.result),/Первое ограничение/);
  await tags.partial.onclick();
  await tags.normal.onclick();
  assert.equal(calls.at(-1)[1].version,"normal");
  await tags.download.onclick();
  assert.equal(downloads[0].name,"dataguard-margin-normal.xlsx");
  assert.equal(downloads[0].size,4);
  assert.equal(calls.length,6);
});

test("evidence highlights the days and amounts behind alternatives without silently changing a register",async()=>{
  const data=example();
  const item=data.result.rows[0];
  data.case="treasury";
  data.policy={...policy,causes:{posting_date:"Учитывали дату проводки"}};
  Object.assign(item,{causes:["posting_date"],ambiguous:false,alternative_totals:{posting_date:"26200.00"},
    posting_effect:[{start:"2025-12-11",until:"2025-12-16",days:5,principal_delta:"1825000.00",interest_delta:"2500.00"}]});
  const {tags}=build({"rules/internal-demo":()=>data});
  await tags.treasury.onclick();
  const normalized=text(tags.result).replace(/\s/g,"");
  assert.match(normalized,/2025-12-11/);
  assert.match(normalized,/1825000,00₽/);
  assert.match(normalized,/2500,00₽/);
  assert.match(normalized,/26200,00₽/);
});

test("replacing a reviewed method shows the stored edition and needs separate explicit consent",async()=>{
  const replacement={edition:8,paused:true,interval:600,incidents:1,
    method:{revision:"previous-source",summary:"Была другая формула",formulas:{market_rwa:"0520"}}};
  const {tags,calls}=build({"rules/internal":()=>({...response(),replacement})});
  await tags.margin.onclick();
  tags.source.value="23";
  await tags.source.onchange();
  tags.day.value=day;
  await tags.preview.onclick();
  assert.match(text(tags.result),/previous-source/);
  assert.match(text(tags.result),/0520/);
  assert.match(text(tags.result),/Изменена редакция/);
  assert.match(text(tags.result),/Открытых инцидентов.*1/);
  assert.match(tags.confirm.textContent,/на паузе/);
  assert.equal(tags.interval.disabled,true);
  assert.equal(tags.interval.value,"600");
  assert.equal(calls.length,2);
  await tags.confirm.onclick();
  assert.equal(calls.at(-1)[1].replace_method,true);
  assert.match(tags.note.textContent,/на паузе/);
  await tags.margin.onclick();
  assert.equal(tags.interval.disabled,false);
  assert.equal(tags.confirm.textContent,"Подтвердить и включить мониторинг");
});

test("old approvals with no method show a review prompt and avoid fake recovered incidents",async()=>{
  const replacement={edition:7,paused:false,interval:300,incidents:0,method:null};
  const {tags,calls}=build({"rules/internal":()=>({...response(),replacement})});
  await tags.margin.onclick();
  tags.source.value="23";
  await tags.source.onchange();
  tags.day.value=day;
  await tags.preview.onclick();
  assert.match(text(tags.result),/прежн.{1,5} формул.{1,4} не сохранена/i);
  assert.match(text(tags.result),/Открытых инцидентов нет/);
  assert.doesNotMatch(text(tags.result),/undefined|устранён|исправлен/i);
  assert.equal(tags.confirm.textContent,"Утвердить замену и пересчитать");
  await tags.confirm.onclick();
  assert.equal(calls.at(-1)[1].interval_seconds,300);
  assert.equal(calls.at(-1)[1].replace_method,true);
});

test("private preview projects exact keys, needs consent and drops data on logout",async()=>{
  const {tags,calls,editor,refreshed}=build();
  await tags.margin.onclick();
  assert.deepEqual(tags.source.children.map(x=>x.value),["","23"]);
  tags.source.value="23";
  await tags.source.onchange();
  assert.equal(tags.confirm.disabled,true);
  assert.equal(tags.download.disabled,true);
  assert.equal(calls.length,1);
  tags.day.value=day;
  await tags.preview.onclick();
  assert.deepEqual(calls[1],["rules/internal",{id:23,case:"margin",table:"margin_report",day}]);
  assert.match(text(tags.result),/<img onerror=alert/);
  assert.equal(tags.confirm.disabled,false);
  tags.interval.value="0";
  await tags.confirm.onclick();
  assert.equal(calls.length,2);
  tags.interval.value="600";
  await tags.confirm.onclick();
  assert.deepEqual(calls.at(-1),["rules/confirm",{token:"signed",confirmed:true,boundary_ok:true,interval_seconds:600}]);
  assert.equal(refreshed(),1);
  await tags.confirm.onclick();
  assert.equal(calls.length,3);
  editor.clear();
  assert.doesNotMatch(text(tags.result),/onerror/);
  assert.equal(tags.source.children.length,0);
  assert.equal(tags.confirm.disabled,true);
});

test("only explicit sandbox load persists workbook and preview never starts monitoring",async()=>{
  const {tags,calls,uploaded}=build();
  await tags.margin.onclick();
  await tags.load.onclick();
  assert.deepEqual(uploaded,[23]);
  assert.deepEqual(calls.map(x=>x[0]),["rules/internal-demo","excel","rules/internal"]);
  assert.equal(calls[1][1].name,"dataguard-margin-fault.xlsx");
  assert.equal(tags.source.value,"23");
  assert.equal(tags.confirm.disabled,false);
  tags.day.value="2026-01-31";
  tags.day.oninput();
  await tags.confirm.onclick();
  assert.equal(calls.length,3);
  assert.doesNotMatch(text(tags.result),/onerror/);
});

test("the first connections response during signup refreshes choices without cancelling a pending public demo",async()=>{
  let finish;
  const {tags,editor}=build({"rules/internal-demo":()=>new Promise(resolve=>{finish=resolve;})});
  const pending=tags.margin.onclick();
  editor.sources([{...book,id:24}]);
  finish(example());
  await pending;
  assert.match(text(tags.result),/Завышенная масса/);
  assert.deepEqual(tags.source.children.map(x=>x.value),["","24"]);
  assert.equal(tags.confirm.disabled,true);
  const next=tags.margin.onclick();
  editor.clear();
  finish(example());
  await next;
  assert.equal(tags.result.children.length,0);
});

test("late replies, replaced workbooks, partial evidence and error messages never revive an old draft",async()=>{
  let finish;
  const {tags,calls,editor}=build({"rules/internal":()=>new Promise(resolve=>{finish=resolve;})});
  await tags.margin.onclick();
  async function pick(){
    tags.source.value="23";
    await tags.source.onchange();
    tags.day.value=day;
  }
  await pick();
  const first=tags.preview.onclick();
  editor.sources([{...book,revision:"2"}]);
  finish(response("old-secret"));
  await first;
  assert.doesNotMatch(text(tags.result),/old-secret/);
  await pick();
  const pending=tags.preview.onclick();
  const data=response("partial-verified");
  data.result.incomplete=true;
  finish(data);
  await pending;
  assert.equal(tags.confirm.disabled,true);
  assert.match(text(tags.result),/partial-verified/);
  const last=tags.preview.onclick();
  editor.clear();
  finish(response("logged-out"));
  await last;
  assert.doesNotMatch(text(tags.result),/logged-out/);
  await tags.confirm.onclick();
  assert.equal(calls.length,4);
});

test("long precise signed amounts stay decimal and external HTML is never parsed",()=>{
  assert.equal(formatMoney("-9999999999999999.95","RUB").replace(/\s/g,""),"−9999999999999999,95₽");
  assert.equal(formatMoney("0.00","USD").replace(/\s/g,""),"0,00USD");
  const code=readFileSync(new URL("../dataguard/workspace_assets/internal_reports.mjs",import.meta.url),"utf8");
  assert.doesNotMatch(code,/innerHTML|outerHTML|insertAdjacentHTML|localStorage|sessionStorage|fetch\(|eval\(/);
});
