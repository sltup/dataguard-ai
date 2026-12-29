import {make, icon, button, gesture, wire, svgNode, createScene, initialLayout, nearestDock} from "./diagram.mjs";
import { rowCount } from "./sheet_guide.mjs";

const canonical=s=>s.toLocaleLowerCase("ru-RU").normalize("NFKC").replaceAll("ё","е").replace(/[^a-zа-я0-9]/g,"");
const lexicon={
  deal:["договор","коддоговора","номердоговора","договорid","договорномер","contractid","contractno","agreementid","dealid"],
  org:["организация","кодорганизации","organizationid","entityid","companyid"],
  client:["клиент","кодклиента","идентификаторклиента","customerid","clientid","контрагент","кодконтрагента"],
  team:["подразделение","отдел","кодотдела","кодподразделения","departmentid","deptid","department","departmentcode"],
  payment:["платеж","идентификаторплатежа","номерплатежа","paymentid"],
  invoice:["номерсчета","invoiceid","invoice","счетнаоплату"],
  product:["артикул","кодтовара","productid","sku","кодпродукта"],
};
const roles=new Map(Object.entries(lexicon).flatMap(([k,g])=>g.map(name=>[name,k])));
const ignored=new Set(["валюта","дата","сумма","оплата","ставка","период","время","amount","value",
  "date","timestamp","currency","unit","price","id","код","номер","название","name","статус","status",
  "validfrom","validto","recordedat","supersededat","reportingstandard","баланс","остаток"]);
export function suggestKeys(a,b) {
  const index=new Map(),res=[];
  for (const right of b) {
    const k=canonical(right),role=roles.get(k);
    if (!k||ignored.has(k)) continue;
    const topic=role||"="+k;
    if (!index.has(topic)) index.set(topic,[]);
    if (index.get(topic).length<8) index.get(topic).push({right,k});
  }
  for (const left of a) {
    const k=canonical(left),role=roles.get(k);
    if (!k||ignored.has(k)) continue;
    for (const r of index.get(role||"="+k)||[]) {
      const weight=(role?5:/id$|^код|^номер/.test(k)?3:0)+(k===r.k?2:0);
      res.push({left,right:r.right,weight});
    }
  }
  return res.sort((a,b)=>b.weight-a.weight).slice(0,8).map(({left,right})=>({left,right}));
}

export function choices(profiles,project) {
  return profiles.filter(p=>p.engine==="duckdb"&&p.revision&&(p.project||"Личное")===project)
    .flatMap(p=>p.sheets.filter(s=>s.headers?.length).map(s=>({id:p.id,table:s.table,label:p.label,
      headers:s.headers,rows:s.rows,revision:p.revision})));
}
function component(links,index) {
  const seen=new Set([index]);
  for (const i of seen) for (const {parent,child} of links) {
    if (parent===i) seen.add(child);
    if (child===i) seen.add(parent);
  }
  return seen;
}
export function canDock(links,a,b) {return a!==b&&!component(links,a).has(b);}
function reverse(edge) {
  if (edge.aggregate?.length) throw Error("Сначала отключи группировку у переворачиваемой связи.");
  return {...edge,parent:edge.child,child:edge.parent,keys:edge.keys.map(k=>({left:k.right,right:k.left}))};
}
function ordered(links) {
  const out=[],seen=new Set();
  for (const n of [0,...links.flatMap(e=>[e.parent,e.child])]) {
    if (seen.has(n)) continue;
    const queue=[n];
    seen.add(n);
    for (const i of queue) for (const edge of links) {
      if (edge.parent!==i&&edge.child!==i) continue;
      const j=edge.parent===i?edge.child:edge.parent;
      if (seen.has(j)) continue;
      seen.add(j);queue.push(j);
      out.push(edge.parent===i?edge:reverse(edge));
    }
  }
  if (out.length!==links.length) throw Error("Между этими таблицами уже есть путь.");
  return out;
}
export function connect(links,a,b,pair) {
  const index=links.findIndex(e=>(e.parent===a&&e.child===b)||(e.parent===b&&e.child===a));
  if (index===-1) {
    if (!canDock(links,a,b)) throw Error("Между таблицами уже есть путь.");
    return ordered([...links,{parent:a,child:b,kind:"left",keys:[pair],aggregate:[]}]);
  }
  const link=links[index],k=link.parent===a?pair:{left:pair.right,right:pair.left};
  if (link.keys.some(p=>p.left===k.left&&p.right===k.right)) return links;
  if (link.keys.length===8||link.keys.some(p=>p.left===k.left||p.right===k.right))
    throw Error("Выбери другое поле. Одна колонка участвует в ключе только один раз.");
  return links.map((e,i)=>i===index?{...e,keys:[...e.keys,k]}:e);
}
export function without(nodes,links,index) {
  const fix=i=>i>index?i-1:i;
  return {nodes:nodes.filter((_,i)=>i!==index),links:ordered(links.filter(e=>e.child!==index&&e.parent!==index)
    .map(e=>({...e,parent:fix(e.parent),child:fix(e.child)})))};
}
export function projected(node,edge) {
  if (!edge?.aggregate?.length) return node.headers;
  const fields=edge.keys.map(k=>k.right);
  for (const {op,field} of edge.aggregate) {
    const base=Array.from(field).slice(0,240).join("")+"_"+op;
    let col=base,count=2;
    while (fields.some(x=>x.toLowerCase()===col.toLowerCase())) col=base+"_"+count++;
    fields.push(col);
  }
  return fields;
}
export function buildPlan(nodes,edges) {
  const links=ordered(edges);
  if (nodes.length<2||links.length+1!==nodes.length||component(links,0).size!==nodes.length)
    throw Error("Соедини все таблицы с основной.");
  const sources=nodes.map((node,i)=>{
    const {id,table,revision,select,rename}=node;
    const fields=projected(node,links.find(l=>l.child===i));
    if (select?.some(k=>!fields.includes(k))||Object.keys(rename||{}).some(k=>!(select||fields).includes(k)))
      throw Error("После группировки проверь выбранные поля.");
    return {id,table,revision,...(select?{select}:{}),...(rename?{rename}:{})};
  });
  return {sources,links};
}
export function describeRisk(s) {
  if (s.many_many) return "Повторяются строки с обеих сторон. Сгруппируй записи или уточни ключ.";
  if (s.extra_left&&s.extra_right) return "Повторы с разных сторон для разных ключей.";
  if (s.extra_left) return "Дополнительных строк слева — "+fmt(s.extra_left)+". Суммы могут задвоиться.";
  if (s.extra_right) return "Строки справочника повторяются "+fmt(s.extra_right)+" раз. Не складывай его показатели.";
  if (!s.matched_left) return "Совпадений нет. Сверь типы, пробелы, регистр и начальные нули.";
  return "Каждой совпавшей строке соответствует одна запись.";
}

export function getPreview({api,render,error}) {
  let seq=0,controller;
  function clear(){seq++;controller?.abort();}
  return {clear,async load(request){
    clear();
    const id=seq;
    controller=new AbortController();
    try {
      const data=await api("marts/preview",request,controller.signal);
      if (id===seq) render(data,request);
    } catch (e) {if (id===seq) error(e);}
  }};
}

const fmt=n=>Number(n).toLocaleString("ru-RU");

const currency=n=>/^(currency|валюта)$/i.test(n);
const symbol=k=>/дат|date|врем|timestamp|_at$|^valid/i.test(k)?"calendar":
  /сумм|оплат|цен|тариф|amount|balance|paid|rate|объ.м|total|^r\d/i.test(k)?"amount":"text";
const money=v=>{
  if (v===null||v===undefined) return "—";
  const [whole,fraction]=String(v).split(".");
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g," ")+(fraction?","+fraction:"");
};
function select(items,value,title) {
  const box=make("select");
  box.setAttribute("aria-label",title);
  for (const i of items) box.add(Array.isArray(i)?new Option(i[1],i[0]):new Option(i,i));
  if (value!==undefined) box.value=value;
  return box;
}
function iconButton(name,title,action,cls="dg-icon-btn") {
  const n=button("",cls,action,title);n.append(icon(name));return n;
}
function tip(txt,warn=false){
  const n=make("div","dg-notice"+(warn?" warn":""));
  n.append(icon(warn?"alert":"check"),make("span","",txt));return n;
}
const statusText={empty:"Нет совпадений. Проверь ключи или сохрани строки основной таблицы.",
  rows:"Больше 50 000 строк. Сгруппируй данные или уточни связи.",cells:"Больше 500 000 ячеек. Оставь нужные колонки.",
  bytes:"Объём результата слишком велик. Сократи число колонок.",standard:"Укажи бизнес-дату и ключ на вкладке «Стандарт»."};
const cardNames={"1:1":"1 : 1","1:N":"1 : N","N:1":"N : 1","N:N":"N : N",mixed:"N ↔ N",none:"0"};
const aggNames={sum:"Сумма",count:"Непустых",min:"Минимум",max:"Максимум"};
const tiny=(str,max=28)=>str.length<=max?str:str.slice(0,max-1)+"…";

export function setupMartStudio({api,imported,analyze}) {
  const ui=id=>document.getElementById("mart-"+id);
  const dlg=ui("dialog"),screen=ui("screen"),world=ui("world"),panel=ui("inspector"),grid=ui("grid");
  const project=ui("project"),name=ui("name"),edges=svgNode("svg",{class:"dg-wires","aria-hidden":"true"});
  let library=[],nodes=[],links=[],boxes=[],cards=[],selected=0,active=0,armed,draft,grain;
  let data,request,account=0,generation=0,loading=false,working=false,confirmed=false,tab="rows";
  const scene=createScene(screen,world,ui("zoom"),()=>boxes);
  const preview=getPreview({api,render:received,error:failed});
  const say=msg=>{ui("status").textContent=msg;};
  function canRun() {return nodes.length>=2&&links.length+1===nodes.length&&!draft;}
  function actionState() {
    ui("run").disabled=loading||working||!canRun();
    ui("save").disabled=loading||working||!canRun()||!data?.snapshot||!name.value.trim()||
      ((data?.repeats||data?.standard?.status==="review")&&!confirmed);
    ui("demo").disabled=ui("example").disabled=!!(loading||working);
    ui("add").disabled=nodes.length>=8||loading||working;
    project.disabled=loading||working;
    ui("close").disabled=working;
    world.inert=panel.inert=ui("grid").inert=working;
  }
  function invalidate(resetGrain=true) {
    generation++;preview.clear();
    loading=confirmed=false;
    data=request=null;
    if (resetGrain) grain=null;
    grid.replaceChildren();
    ui("paging").replaceChildren();
    ui("standard").classList.remove("flag");
    say("");
    actionState();
  }
  function failed(e) {
    invalidate(false);
    drawLinks();inspect();renderResults();
    say(e.status===400||e.status===409?e.message:e.status===404?"Таблица больше не доступна. Обнови подключения.":
      "Не удалось подтвердить источники. Проверь подключение.");
  }
  function received(result,payload) {
    loading=false;
    data=result;request=payload;
    confirmed=false;
    drawLinks();inspect();
    if (result.blocked==="standard") tab="standard";
    ui("standard").classList.toggle("flag",result.standard?.status!=="ready");
    renderResults();
    if (data.blocked) say(statusText[data.blocked]);
    else if (data.repeats||data.standard?.status==="review") {
      const t=make("label","mart-confirm"),check=make("input");
      check.type="checkbox";
      check.id="mart-confirm";
      check.onchange=()=>{confirmed=check.checked;actionState();};
      t.append(check,make("span","",data.repeats?"Оставить детализацию с повторами":"Сохранить с отмеченными проблемами"));
      ui("status").replaceChildren(t);
    } else say("Готово · "+rowCount(data.row_count)+" · полей "+fmt(data.columns.length));
    actionState();
  }
  async function run(details=true,offset=0,stamp=null) {
    if (!canRun()||working) return;
    let plan;
    try {plan=buildPlan(nodes,links);}
    catch(e){say(e.message);return;}
    if (grain) plan.grain=grain;
    invalidate(false);loading=true;
    actionState();say("Проверяю связи и ключи…");
    grid.replaceChildren(make("div","dg-wait","Рассчитываю размер витрины…"));
    await preview.load({plan,details,offset,limit:12,...(stamp?{snapshot:stamp}:{})});
  }
  function clearMap() {
    nodes=[];links=[];boxes=[];cards=[];
    selected=active=0;armed=draft=null;
    tab="rows";name.value="";
    closePicker();
    invalidate();render();
  }
  function sources(profiles) {
    const list=profiles.filter(s=>s.engine==="duckdb"&&s.revision);
    const names=[...new Set(list.map(p=>p.project||"Личное"))],old=project.value;
    library=list.map(p=>({id:p.id,engine:p.engine,label:p.label,project:p.project,revision:p.revision,sheets:p.sheets}));
    project.replaceChildren(...(names.length?names:["Личное"]).map(x=>new Option(x,x)));
    if (names.includes(old)) project.value=old;
    if (nodes.some(n=>!library.some(p=>p.id===n.id&&p.revision===n.revision))) {
      clearMap();
      say("Состав источников изменился. Выбери актуальные таблицы.");
    }
  }
  function clear() {
    account++;working=loading=false;
    if (dlg.open) dlg.close();
    library=[];project.replaceChildren();clearMap();
  }
  function closePicker() {
    ui("picker").hidden=true;
    ui("choices").replaceChildren();ui("find").value="";
    ui("add").setAttribute("aria-expanded","false");
  }
  function choose() {
    const list=ui("choices"),needle=ui("find").value.trim().toLowerCase();
    const available=choices(library,project.value).filter(s=>!nodes.some(n=>n.id===s.id&&n.table===s.table)
      &&(s.table+" "+s.label).toLowerCase().includes(needle));
    list.replaceChildren();
    if (!available.length) list.append(make("p","dg-note","Нет доступных листов. Загрузи файл или смени проект."));
    for (const item of available.slice(0,100)) {
      const b=button("","dg-choice",()=>{
        if (nodes.length>=8) return;
        nodes.push(item);selected=nodes.length-1;armed=draft=null;
        closePicker();invalidate();render(true);
      });
      const lines=make("span");
      lines.append(make("strong","",item.table),make("small","",item.label+" · "+rowCount(item.rows)));
      b.append(icon("table"),lines,make("b","","+"));list.append(b);
    }
    if (available.length>100) list.append(make("p","dg-note","Первые 100 листов. Уточни поиск."));
  }
  ui("add").onclick=()=>{
    if (!ui("picker").hidden) {closePicker();return;}
    choose();ui("picker").hidden=false;
    ui("add").setAttribute("aria-expanded","true");ui("find").focus();
  };
  ui("find").oninput=choose;
  dlg.addEventListener("pointerdown",e=>{
    if (!ui("picker").hidden&&!e.target.closest("#mart-add,#mart-picker")) closePicker();
  });
  function focusEdge(i) {
    active=i;draft=armed=null;tab="rows";
    render();
  }
  function offer(a,b,pair) {
    if (a===b||working) return;
    const current=links.find(e=>e.child===b&&e.parent===a||e.parent===b&&e.child===a);
    if (!current&&!canDock(links,a,b)) {say("Уже есть путь. Для нового ключа выбери соседние таблицы.");return;}
    const direction=current?current.parent:component(links,a).has(0)?a:component(links,b).has(0)?b:Math.min(a,b);
    if (direction!==a) {
      [a,b]=[b,a];
      if (pair) pair={left:pair.right,right:pair.left};
    }
    const suggestions=suggestKeys(nodes[a].headers,nodes[b].headers);
    draft={a,b,pair:pair||suggestions[0]||{left:"",right:""},suggestions};
    armed=null;
    invalidate(false);render();
  }
  function setLinks(next,idx,rerun=false) {
    const old=links;
    links=next;active=Math.max(0,idx);armed=draft=null;
    nodes.forEach((n,i)=>{
      if (JSON.stringify(projected(n,old.find(e=>e.child===i)))!==JSON.stringify(projected(n,next.find(e=>e.child===i)))) {
        delete n.select;delete n.rename;
      }
    });
    tab="rows";invalidate();render();
    if (rerun&&canRun()) run(true);
  }
  function propose(i,field) {
    if (armed&&i!==armed.i) offer(armed.i,i,{left:armed.field,right:field});
    else {
      armed=armed?.field===field&&armed.i===i?null:{i,field};draft=null;
      render();
    }
  }
  function point(i,field,other) {
    const b=boxes[i],target=boxes[other],node=cards[i];
    const port=[...node.querySelectorAll(".mart-field")].find(f=>f.dataset.name===field);
    const offset=port?port.offsetTop+port.offsetHeight/2-port.parentNode.scrollTop:32;
    const right=target.x+target.w/2>b.x+b.w/2;
    return {x:b.x+(right?b.w:0),y:b.y+Math.max(28,Math.min(b.h-16,offset))};
  }

  function drawLinks() {
    edges.replaceChildren();
    for (const el of world.querySelectorAll(".mart-edge")) el.remove();
    if (!nodes.length||!boxes.length) return;
    function draw(a,b,pair,index,suggested=false,label=false) {
      const start=point(a,pair.left,b),end=point(b,pair.right,a);
      const {x,y,d}=wire(start,end),stats=data?.links?.[index];
      const isActive=suggested||!draft&&index===active;
      const group=svgNode("g",{class:"dg-path"+(isActive?" current":"")+(suggested?" sketch":"")});
      const hit=svgNode("path",{d,class:"dg-hit"});
      if (!suggested) hit.onclick=()=>focusEdge(index);
      group.append(svgNode("path",{d,class:"dg-halo"}),svgNode("path",{d,class:"dg-line"}),hit);
      for (const p of [start,end]) group.append(svgNode("circle",{cx:p.x,cy:p.y,r:5}));
      edges.append(group);
      if (label&&!suggested) {
        const e=links[index],pill=button(stats?cardNames[stats.cardinality]:["LEFT","INNER","FULL"][["left","inner","full"].indexOf(e.kind)],
          "mart-edge"+(isActive?" current":""),()=>focusEdge(index),
          nodes[a].table+" → "+nodes[b].table+" · "+e.keys.map(k=>k.left+" = "+k.right).join(" и "));
        pill.style.left=x+"px";pill.style.top=y+"px";
        pill.setAttribute("aria-pressed",String(isActive));
        if (e.aggregate?.length) pill.prepend(make("b","","Σ "));
        world.append(pill);
      }
    }
    links.forEach((edge,i)=>edge.keys.forEach((k,j)=>draw(edge.parent,edge.child,k,i,false,!j)));
    if (draft) draw(draft.a,draft.b,draft.pair,-1,true);
  }
  function position(card,i) {
    card.style.transform=`translate(${boxes[i].x}px,${boxes[i].y}px)`;
  }
  function arrange() {
    if (!dlg.open) return;
    boxes=initialLayout(cards.map(c=>({w:c.offsetWidth,h:c.offsetHeight})));
    cards.forEach(position);
    scene.fit();drawLinks();
  }
  function dismiss(i) {
    try {
      const next=without(nodes,links,i);
      nodes=next.nodes;links=next.links;
      selected=active=0;draft=armed=null;
      invalidate();render(true);
    } catch (e) {say(e.message);}
  }
  function dragCard(event,i,card) {
    const start=boxes[i],scale=scene.scale;
    let dock=null;
    const finish=()=>{
      card.classList.remove("moving");
      cards.forEach(c=>c.classList.remove("snap"));
      for (const field of world.querySelectorAll(".suggest")) field.classList.remove("suggest");
      if (dock!==null) {
        const near=boxes[dock];
        const dir=start.x>=near.x?1:-1;
        boxes[i]={...start,x:near.x+dir*(start.w+108),y:near.y+dir*37};
        position(card,i);scene.fit();
      }
      hint();drawLinks();
    };
    gesture(event,{
      start:()=>card.classList.add("moving"),
      move:(dx,dy)=>{
        boxes[i]={...start,x:start.x+dx/scale,y:start.y+dy/scale};position(card,i);
        const j=nearestDock(boxes,i,k=>canDock(links,i,k));
        if (j!==dock) {
          cards.forEach((c,n)=>c.classList.toggle("snap",n===j));
          for (const field of world.querySelectorAll(".suggest")) field.classList.remove("suggest");
          dock=j;
          if (j!==null) {
            const key=suggestKeys(nodes[i].headers,nodes[j].headers)[0];
            if (key) {
              for (const [k,v] of [[i,key.left],[j,key.right]]) {
                [...cards[k].querySelectorAll(".mart-field")].find(f=>f.dataset.name===v)?.classList.add("suggest");
              }
            }
            ui("tip").textContent=key?"Связать «"+tiny(key.left)+"» и «"+tiny(key.right)+"»":"Отпусти карточку, чтобы выбрать ключи";
          } else hint();
        }
        drawLinks();
      },
      end:()=>{finish();if (dock!==null) offer(i,dock);},
      stop:()=>{boxes[i]=start;dock=null;position(card,i);finish();},
    });
  }
  function dragField(event,i,field) {
    let candidate;
    const line=svgNode("path",{class:"dg-drawing"});
    const clean=()=>{candidate?.classList.remove("suggest");line.remove();hint();};
    gesture(event,{
      start:()=>edges.append(line),
      move:(_,__,e)=>{
        const mouse=scene.point(e),b=boxes[i],x=b.x+(mouse.x>b.x+b.w/2?b.w:0);
        const rect=field.getBoundingClientRect(),y=b.y+(rect.y+rect.height/2-cards[i].getBoundingClientRect().y)/scene.scale;
        line.setAttribute("d",wire({x,y},mouse).d);
        candidate?.classList.remove("suggest");
        candidate=document.elementFromPoint(e.clientX,e.clientY)?.closest(".mart-field");
        if (candidate&&Number(candidate.dataset.node)!==i) candidate.classList.add("suggest");
      },
      end:()=>{
        clean();
        if (candidate) offer(i,Number(candidate.dataset.node),{left:field.dataset.name,right:candidate.dataset.name});
      },stop:clean,
    });
  }
  function tableCard(t,i) {
    const card=make("article","mart-node dg-node tone-"+i%4);
    card.id="mart-node-"+i;
    const head=make("div","mart-head");
    const handle=button("","mart-grab",()=>{
      if (armed&&armed.i!==i) {
        const f=suggestKeys([armed.field],t.headers)[0];
        offer(armed.i,i,f||{left:armed.field,right:""});return;
      }
      const linked=links.findIndex(e=>e.child===i||e.parent===i);
      selected=i;
      if (linked>=0) focusEdge(linked);
      else {inspect();scene.focus(boxes[i]);}
    },t.table+" · "+t.label+" · Перетащить таблицу");
    handle.onpointerdown=e=>dragCard(e,i,card);
    const mark=make("b","mart-table-symbol"),copy=make("span");
    mark.append(icon("table"));
    copy.append(make("strong","",t.table),make("small","",(i===0?"Основная  ·  ":"")+rowCount(t.rows)));
    handle.append(mark,copy,icon("drag"));
    head.append(handle,iconButton("close","Убрать "+t.table,()=>dismiss(i),"mart-remove"));
    const body=make("div","mart-fields dg-scroll");
    const keys=new Set();
    for (const e of links) for (const k of e.keys) {
      if (i===e.parent) keys.add(k.left);
      if (i===e.child) keys.add(k.right);
    }
    if (draft?.a===i) keys.add(draft.pair.left);
    if (draft?.b===i) keys.add(draft.pair.right);
    const visible=t.headers.length>48?[...new Set([...keys,...t.headers.slice(0,48)])]:t.headers;
    for (const field of visible.filter(Boolean)) {
      const isKey=keys.has(field);
      const b=button("","mart-field"+(isKey?" linked":""),()=>propose(i,field),t.table+" · "+field);
      b.dataset.node=String(i);b.dataset.name=field;
      b.setAttribute("aria-pressed",String(i===armed?.i&&field===armed.field));
      b.onpointerdown=e=>dragField(e,i,b);
      b.append(icon(isKey?"key":symbol(field)),make("span","",field));
      const aggregate=links.find(e=>e.child===i)?.aggregate?.find(a=>a.field===field);
      if (aggregate) b.append(make("em","",aggNames[aggregate.op]));
      if (isKey) b.append(make("b","mart-pin",""));
      body.append(b);
    }
    body.onscroll=drawLinks;
    card.append(head,body);
    if (t.headers.length>6) card.append(button("Все поля · "+fmt(t.headers.length),"mart-all",()=>showFields(i)));
    return card;
  }
  function hint() {
    ui("tip").textContent=!nodes.length?"":draft?"Проверь поля связи справа":armed?
      "Выбрано «"+tiny(armed.field)+"». Нажми поле второй таблицы":
      "Тяни таблицу за заголовок или соедини два поля";
  }
  function render(layout=false) {
    ui("empty").hidden=nodes.length>0;
    ui("count").textContent=nodes.length?fmt(nodes.length)+" из 8":"";
    cards=nodes.map(tableCard);
    ui("mobile-focus").replaceChildren(...nodes.map((n,i)=>button(n.table,"dg-tag",()=>scene.focus(boxes[i]))));
    world.replaceChildren(edges,...cards);
    if (layout||cards.length!==boxes.length) arrange();
    else {
      cards.forEach((c,i)=>{boxes[i].h=c.offsetHeight;position(c,i);});
      drawLinks();
    }
    hint();inspect();renderResults();actionState();
  }

  function pairEditor(a,b,pair,change) {
    const row=make("div","mart-pair");
    const choose=(i,v,label)=>select([["","Выбери поле"],...nodes[i].headers],v,label);
    const l=choose(a,pair.left,"Левое поле"),r=choose(b,pair.right,"Правое поле");
    l.onchange=r.onchange=()=>change({left:l.value,right:r.value});
    row.append(l,make("span","","="),r);
    return row;
  }
  function showFields(i) {
    panel.replaceChildren();
    const search=make("input"),all=make("div","mart-search-fields");
    search.type="search";search.placeholder="Найди поле";
    search.setAttribute("aria-label","Найти поле таблицы");
    const refresh=()=>{
      const found=nodes[i].headers.filter(h=>h.toLowerCase().includes(search.value.trim().toLowerCase()));
      all.replaceChildren(...found.slice(0,100).map(h=>button(h,"dg-choice",()=>propose(i,h))));
    };
    search.oninput=refresh;
    panel.append(button("←  К связям","dg-link",inspect),make("h3","",nodes[i].table),search,all);
    refresh();search.focus();
  }
  function title(txt,a,b) {
    const sub=make("div","mart-side-title");
    sub.append(make("span","dg-eyebrow",txt));
    if (links.length>1&&!draft) {
      const current=select(links.map((e,i)=>[String(i),(i+1)+" / "+links.length]),String(active),"Выбери связь");
      current.onchange=()=>focusEdge(Number(current.value));
      sub.append(current);
    }
    const names=make("h3","mart-edge-title");
    names.append(make("span","",nodes[a].table),make("b","","→"),make("span","",nodes[b].table));
    panel.append(sub,names);
  }
  function inspect() {
    panel.replaceChildren();
    if (draft) {
      const {a,b,pair,suggestions}=draft;
      title("Предложенная связь",a,b);
      const accept=button("Соединить","dg-action",()=>{
        try {
          const next=connect(links,a,b,draft.pair);
          const index=next.findIndex(e=>e.parent===a&&e.child===b||e.parent===b&&e.child===a);
          setLinks(next,index);
        } catch(e){say(e.message);}
      });
      accept.id="mart-accept-link";
      accept.disabled=!pair.left||!pair.right;
      panel.append(make("p","dg-note","Совпадение названий подсказывает ключ. Убедись, что оба поля обозначают один объект."),
        pairEditor(a,b,pair,k=>{draft.pair=k;accept.disabled=!k.left||!k.right;drawLinks();}));
      if (suggestions.length>1) {
        const list=make("div","mart-alt-keys");
        for (const k of suggestions) list.append(button(k.left+" = "+k.right,"dg-link",()=>{draft.pair=k;render();}));
        panel.append(list);
      }
      panel.append(accept,button("Отмена","dg-link",()=>{draft=null;render();}));
      return;
    }
    const e=links[active];
    if (!e) {
      panel.append(make("span","dg-eyebrow","С чего начать"),make("h3","","Собери свою витрину"));
      const steps=[["Добавь таблицы","Выбери листы одного проекта. Первый станет основным."],
        ["Соедини их","Подтяни карточки друг к другу и подтверди ключи."],
        ["Проверь результат","Посмотри, какие строки пропали или повторились. Для готовой витрины нужны дата и ключ."]];
      for (const [j,[t,body]] of steps.entries()) {
        const row=make("div","mart-guide"),s=make("div");
        s.append(make("strong","",t),make("p","dg-note",body));row.append(make("b","",j+1),s);panel.append(row);
      }
      if (nodes.length>1) panel.append(button("Выбрать поля вручную","dg-alt",()=>offer(0,selected||1)));
      return;
    }
    const update=(patch,auto=false)=>setLinks(links.map((l,i)=>i===active?{...l,...patch}:l),active,auto);
    title("Связь таблиц",e.parent,e.child);
    const modes=make("div","mart-modes");
    for (const [kind,label,title] of [["left","Слева","Все строки основной части схемы"],["inner","Общие","Только совпадения"],["full","Все","Сохранять и несовпавшие строки обеих таблиц"]]) {
      const btn=button("","mart-kind "+kind,()=>update({kind}),title);
      btn.setAttribute("aria-pressed",String(e.kind===kind));
      btn.append(make("i"),make("span","",label));modes.append(btn);
    }
    panel.append(modes);
    for (const [i,k] of e.keys.entries()) {
      const row=pairEditor(e.parent,e.child,k,pair=>{
        if (!pair.left||!pair.right||e.keys.some((p,x)=>i!==x&&(p.left===pair.left||p.right===pair.right))) {
          say("В составном ключе каждое поле используется один раз.");inspect();return;
        }
        update({keys:e.keys.map((v,j)=>j===i?pair:v)});
      });
      if (e.keys.length>1) row.append(iconButton("close","Убрать часть ключа",()=>update({keys:e.keys.filter((_,j)=>i!==j)})));
      panel.append(row);
    }
    const tools=make("div","mart-side-title");
    const add=button("+ Поле ключа","dg-link",()=>offer(e.parent,e.child,{left:"",right:""}));
    add.disabled=e.keys.length===8;
    const del=button("Разъединить","dg-link danger",()=>setLinks(links.filter((_,i)=>i!==active),0));
    del.id="mart-unlink";tools.append(add,del);panel.append(tools);
    const s=data?.links?.[active];
    if (s) {
      const counts=make("div","mart-match");
      const pct=s.left?Math.round(s.matched_left/s.left*100):0;
      const line=make("div","mart-side-title");
      line.append(make("strong","","Совпало слева"),make("b","",s.matched_left+" из "+s.left));
      const bar=make("progress");bar.max=100;bar.value=pct;bar.setAttribute("aria-label","Доля совпавших строк слева");
      counts.append(line,bar,make("small","","Без пары · слева "+fmt(s.only_left)+"  /  справа "+fmt(s.only_right)));
      panel.append(counts);
      if (s.extra_left||s.extra_right||!s.matched_left) panel.append(tip(describeRisk(s),true));
      if (s.incomplete) panel.append(tip("Неполных агрегатов — "+s.incomplete+". Вместо частичных сумм оставлены пропуски.",true));
      if (s.shared.length&&s.extra_left) panel.append(make("small","dg-note","Проверь также · "+s.shared.slice(0,4).join(", ")));
    } else panel.append(make("p","dg-note","Сравниваем значения точно. Пустые ключи не образуют пару. Нажми «Предпросмотр», чтобы увидеть строки и повторы."));
    const nums=s?.numeric?.filter(k=>!currency(k))||[];
    const quick=nums.filter(k=>symbol(k)==="amount");
    if (s?.extra_left&&!e.aggregate?.length&&(quick.length===1||nums.length===1)) {
      const field=quick[0]||nums[0];
      const sum=button("Σ  Сложить «"+tiny(field,23)+"» по ключу","dg-sum",()=>update({aggregate:[{field,op:"sum"}]},true));
      sum.id="mart-quick-sum";panel.append(sum);
    }
    if (e.aggregate?.length) {
      for (const [i,m] of e.aggregate.entries()) {
        const pill=button("Σ  "+aggNames[m.op]+" · "+m.field+"  ×","dg-sum",
          ()=>update({aggregate:e.aggregate.filter((_,j)=>i!==j)}));
        pill.title="Убрать группировку поля "+m.field;panel.append(pill);
      }
      panel.append(make("small","dg-note","Останутся ключи и выбранные показатели. Другие колонки правой таблицы скрыты."));
    }
    const options=make("details","mart-aggs");
    const by=select(nodes[e.child].headers,nums[0],"Показатель для группировки");
    const operation=select(Object.entries(aggNames),"sum","Способ группировки");
    options.append(make("summary","",e.aggregate?.length?"Добавить показатель":"Группировка по ключу"),
      make("p","dg-note","Сначала свернуть правую таблицу до одной строки на ключ, затем присоединить её."),
      by,operation,button("Применить","dg-alt",()=>{
        if (e.aggregate.some(m=>m.field===by.value&&m.op===operation.value)) return;
        update({aggregate:[...e.aggregate,{field:by.value,op:operation.value}]});
      }));
    panel.append(options);
  }

  function columnPicker() {
    if (!nodes.length) return;
    const sheets=select(nodes.map((n,i)=>[String(i),n.table]),String(Math.min(selected,nodes.length-1)),"Источник колонок");
    const find=make("input");find.placeholder="Найди колонку";find.type="search";
    find.setAttribute("aria-label","Найти колонку");
    const box=make("div","mart-columns");
    const refresh=()=>{
      const i=Number(sheets.value),src=nodes[i];
      const options=projected(src,links.find(l=>l.child===i));
      const picked=new Set(src.select||options);
      const subset=options.filter(k=>k.toLowerCase().includes(find.value.toLowerCase())).slice(0,100);
      box.replaceChildren();
      for (const field of subset) {
        const cell=make("div","mart-column"),text=make("label"),check=make("input"),alias=make("input");
        check.type="checkbox";check.checked=picked.has(field);text.append(check,make("span","",field));
        alias.value=Object.hasOwn(src.rename||{},field)?src.rename[field]:"";
        alias.placeholder="Новое имя";alias.maxLength=96;alias.disabled=!check.checked;
        alias.setAttribute("aria-label","Название в результате для "+field);
        const update=()=>{
          if (check.checked) picked.add(field);else picked.delete(field);
          src.select=options.filter(k=>picked.has(k));
          if (src.select.length===options.length) delete src.select;
          const rename=new Map(Object.entries(src.rename||{}));
          if (check.checked&&alias.value.trim()) rename.set(field,alias.value.trim());else rename.delete(field);
          src.rename=Object.fromEntries(rename);
          // Keep the search and scroll position while clearing any previously returned row data.
          const container=box.parentNode;
          invalidate();grid.append(container);drawLinks();inspect();
          alias.disabled=!check.checked;
          say("Обнови предпросмотр после выбора колонок.");
        };
        check.onchange=alias.onchange=update;
        cell.append(text,alias);box.append(cell);
      }
    };
    find.oninput=refresh;
    sheets.onchange=()=>{selected=Number(sheets.value);refresh();};
    const tools=make("div","dg-group");
    for (const [label,all] of [["Все",true],["Ни одной",false]]) tools.append(button(label,"dg-link",()=>{
      const n=nodes[Number(sheets.value)];
      if (all) delete n.select;else {n.select=[];delete n.rename;}
      invalidate();drawLinks();inspect();renderResults();
    }));
    const wrapper=make("div","mart-config");
    tools.prepend(sheets,find);wrapper.append(tools,box);grid.append(wrapper);refresh();
  }
  function showStandard() {
    const s=data.standard;
    if (!s) return;
    const wrap=make("div","mart-config");
    const head=make("div","mart-quality");
    const dates=select([["","Выбери бизнес-дату"],...data.columns],s.date||"","Бизнес-дата");
    const chosen=new Set(s.keys);
    const picker=select([["","Добавить поле ключа"],...data.columns],"","Добавить поле ключа");
    const keys=make("div","dg-group mart-tags");
    function changed(){
      data.snapshot=null;
      confirmed=false;
      grain={date:dates.value,keys:[...chosen]};
      say("Ключ изменён. Проверь его перед сохранением.");
      actionState();
      refresh();
    }
    function refresh(){
      keys.replaceChildren();
      for (const k of chosen) keys.append(button(k+" ×","dg-tag",()=>{chosen.delete(k);changed();}));
      for (const opt of picker.options) opt.disabled=chosen.has(opt.value)||opt.value===dates.value;
    }
    dates.onchange=()=>{chosen.delete(dates.value);changed();};
    picker.onchange=()=>{if (picker.value&&chosen.size<8) chosen.add(picker.value);picker.value="";changed();};
    refresh();
    const update=button("Проверить ключ","dg-alt",()=>{
      if (!dates.value||!chosen.size) {say("Укажи бизнес-дату и хотя бы одно поле ключа.");return;}
      grain={date:dates.value,keys:[...chosen]};run(true);
    });
    const dateGroup=make("label","","Бизнес-дата");dateGroup.append(dates);
    const keyGroup=make("label","","Ключ на эту дату");keyGroup.append(picker);
    head.append(dateGroup,keyGroup,keys,update);
    const health=tip("Строк с датой и ключом "+fmt(s.usable)+" из "+fmt(s.rows)+
      ". Ошибок дат "+fmt(s.invalid_dates)+", пустых ключей "+fmt(s.incomplete_keys)+", повторов "+fmt(s.duplicates)+".",s.status!=="ready");
    wrap.append(head,health,make("p","dg-note",s.history?"Временные интервалы заполнены и согласованы.":
      "История версий ограничена. "+(s.missing_history.length?"Не хватает "+s.missing_history.join(", "):
       "Проверь поля времени и границы интервалов. Строк с ошибками — "+s.invalid_history)+". Для обычной аналитики эти поля необязательны."));
    grid.append(wrap);
  }
  function tabular(cols,rows,styles) {
    const table=make("table"),tr=table.createTHead().insertRow(),body=table.createTBody();
    for (const [i,c] of cols.entries()) {
      const field=styles?.[i],th=make("th");
      if (field) {
        const dot=make("b","mart-dot tone-"+field.source%4);
        th.title=nodes[field.source].table+" · "+field.field;th.append(dot);
      }
      th.append(make("span","",c));tr.append(th);
    }
    for (const values of rows) {
      const row=body.insertRow();
      for (const [i,value] of values.entries()) {
        const col=row.insertCell();
        const numeric=styles&&symbol(cols[i])==="amount"&&/^-?\d+(\.\d+)?$/.test(value);
        col.textContent=numeric?money(value):value===null?"—":tiny(String(value),220);
        if (value===null) col.className="mart-absent";
        if (!styles&&i===2&&value!=="0") col.className="mart-warn";
        col.title=value??"Нет значения";
      }
    }
    grid.append(table);
  }
  function renderResults() {
    const paging=ui("paging");
    grid.replaceChildren();paging.replaceChildren();
    for (const t of ["rows","projection","standard","effects"]) ui(t).setAttribute("aria-pressed",String(tab===t));
    if (tab==="projection"&&nodes.length) {columnPicker();return;}
    if (!data) {
      grid.append(make("p","dg-wait",canRun()?"Предпросмотр покажет совпадения, пропуски и повторы до создания витрины.":
        "Здесь появятся первые строки результата. Исходные таблицы останутся без изменений."));
      return;
    }
    if (data.blocked&&data.blocked!=="standard") {grid.append(tip(statusText[data.blocked],true));return;}
    if (tab==="standard") {showStandard();return;}
    if (!data.rows.length) {
      grid.append(button("Показать строки","dg-alt",()=>run(true,0,data.snapshot)));return;
    }
    if (tab==="effects") {
      const rows=data.effects.map(x=>[x.column,money(x.before),money(x.repeated),money(x.omitted),money(x.after),x.missing]);
      if (data.incomparable?.length) grid.append(tip("Разные валюты, единицы или контексты. Общую сумму по таблицам "+
        data.incomparable.map(i=>nodes[i].table).join(", ")+" не показываем.",true));
      if (rows.length) {
        tabular(["Числовое поле","До соединения","Повторено","Не вошло","В результате","Пусто"],rows);
        grid.append(make("p","dg-note","Сравниваем заполненные числа после выбранной группировки. Для ставок и долей суммы не имеют экономического смысла."));
      } else if (!data.incomparable?.length) grid.append(tip("У выбранных числовых полей нет повторов и потерь при соединении."));
      return;
    }
    const offset=request.offset;
    paging.append(make("span","",fmt(offset+1)+"–"+fmt(offset+data.rows.length)+" из "+fmt(data.row_count)));
    if (offset>0) paging.append(button("‹","dg-icon-btn",()=>run(true,Math.max(0,offset-12),data.snapshot),"Назад"));
    if (data.next!==null) paging.append(button("›","dg-icon-btn",()=>run(true,data.next,data.snapshot),"Вперёд"));
    paging.append(button("Скрыть","dg-link",()=>{
      data={...data,rows:[],effects:[]};
      renderResults();
    }));
    tabular(data.columns,data.rows,data.fields);
  }
  for (const t of ["rows","effects","projection","standard"]) ui(t).onclick=()=>{tab=t;renderResults();};
  name.oninput=actionState;
  ui("arrange").onclick=arrange;
  ui("run").onclick=()=>{tab="rows";run(true);};
  ui("upload").onclick=()=>{dlg.close();document.getElementById("excel-sandbox").scrollIntoView();};
  ui("close").onclick=()=>dlg.close();
  project.onchange=clearMap;
  const open=()=>{
    if (!dlg.open) dlg.showModal();
    render(true);
  };
  ui("link").onclick=ui("open").onclick=open;
  dlg.addEventListener("cancel",e=>{
    if (working) e.preventDefault();
    else if (!ui("picker").hidden) {e.preventDefault();closePicker();}
    else if (draft||armed) {e.preventDefault();draft=armed=null;render();}
  });
  dlg.addEventListener("close",()=>{generation++;clearMap();});
  async function demo() {
    if (loading||working) return;
    clearMap();loading=true;actionState();
    const id=generation,user=account;
    say("Загружаю три учебных регистра…");
    try {
      const {synthetic,xlsx,links:example}=await api("marts/example");
      if (id!==generation||!dlg.open) return;
      if (!synthetic||!xlsx||xlsx.length>1000000) throw Error();
      const f=new File([Uint8Array.from(atob(xlsx),c=>c.charCodeAt(0))],"mart-example.xlsx",
        {type:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"});
      const p=await api("excel",f,undefined,undefined,undefined,project.value);
      if (id!==generation||user!==account) return;
      await imported(p.id);
      if (id!==generation||user!==account||!dlg.open) return;
      project.value=p.project;
      nodes=choices(library,project.value).filter(s=>s.id===p.id);
      if (nodes.length!==3) throw Error();
      links=example.map(e=>({...e,aggregate:[]}));
      name.value="Контроль оплат";
      grain={date:"Дата",keys:["Договор"]};
      loading=false;render(true);
      await run(true);
    } catch (e) {if (id===generation) failed(e);}
  }
  ui("demo").onclick=ui("example").onclick=demo;
  ui("save").onclick=async()=>{
    if (working||!data?.snapshot||ui("save").disabled) return;
    const id=account;
    working=true;
    actionState();say("Создаю отдельную витрину…");
    let result;
    try {
      result=await api("marts/create",{name:name.value.trim(),plan:request.plan,snapshot:data.snapshot,
        acknowledge_repeats:confirmed});
    } catch(e) {
      if (id===account) failed(e);
    } finally {working=false;actionState();}
    if (result&&id===account) {dlg.close();await analyze(result);}
  };
  return {sources,clear};
}
