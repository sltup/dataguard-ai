// The operator views curated rules and anonymous tickets in separate scenes.
import { make,button,svgNode,icon,createScene,gesture,wire } from "./diagram.mjs";

const names={cbr:"Банк России",minfin:"Минфин",fns:"ФНС",basel:"Basel"};
const authorityOrder=Object.keys(names);
const sectionShort={
  "Банковские показатели ЦБ РФ":"Банковские показатели",
  "Платёжные документы и выдача кредитов":"Платежи и выдача кредитов",
  "Сверки РСБУ и МСФО, введённых в РФ":"Сверки РСБУ и МСФО",
};
const period=s=>s.split("-").reverse().join(".");
const shorten=(s,n)=>s.length>n?s.slice(0,n-1)+"…":s;
const normalized=s=>s.toLowerCase().replaceAll("ё","е").replace(/[^a-zа-я0-9]/g,"");
const propIds=(book,keys)=>[...new Set(keys.map(k=>book.rules[k].property_id))];
const part=(s,keys)=>keys.filter(k=>s(k));
const color=row=>["green","blue","amber","purple"][authorityOrder.indexOf(row.authority)]||"blue";
const reaction={benchmark:"Сравнительный ориентир",regulatory_threshold:"Регуляторный порог",review:"Сигнал для сверки"};
const hostnames=new Set(["www.cbr.ru","cbr.ru","minfin.gov.ru","www.consultant.ru","legalacts.ru",
  "www.bis.org","www.garant.ru","www.nalog.gov.ru"]);
export function trusted(url) {
  try {
    const u=new URL(url);
    if (u.protocol==="https:"&&hostnames.has(u.host)&&!u.username&&!u.password) return u.href;
  } catch { /* Missing references remain plain text. */ }
  return null;
}
export function periodText(s) {
  const last=new Date(s.valid_to+"T00:00:00Z");
  last.setUTCDate(last.getUTCDate()-1);
  return period(s.valid_from)+" – "+period(last.toISOString().slice(0,10));
}
export function eligible(book,{authority,section,standard,scope,query="",ranked=[]}) {
  const q=normalized(query);
  const items=[];
  for (const [key,r] of Object.entries(book.rules)) {
    const p=book.properties[r.property_id];
    if (authority&&r.authority!==authority||section&&p.section!==section||standard&&r.standard!==standard||
        scope&&r.scope!==scope) continue;
    let score=0;
    if (q) {
      const row=[p.title,p.description||p.statement,p.section,r.document,r.title,r.scope_label,r.label,
        r.clause,r.method,r.expression,...r.fields,...(r.codes||[])].filter(Boolean).map(normalized);
      if (normalized(r.fields[0]||"")===q||normalized(r.code||"")===q) score=9;
      else if (normalized(p.title).includes(q)) score=7;
      else if (row.some(t=>t.includes(q))) score=5;
      const pos=ranked.indexOf(key);
      if (pos>=0) score+=4/(1+pos*.1);
      if (!score) continue;
    } else if (query.trim()) continue;
    items.push({key,score});
  }
  return items.sort((a,b)=>b.score-a.score).map(v=>v.key);
}

export function overview(book,keys) {
  const nodes=[],edges=[];
  if (!keys.length) return {nodes,edges};
  let row=0;
  for (const authority of authorityOrder) {
    const group=part(k=>book.rules[k].authority===authority,keys);
    const sections=[...new Set(group.map(k=>book.properties[book.rules[k].property_id].section))];
    if (!sections.length) continue;
    const aId="a-"+authority,tone=color({authority});
    nodes.push({id:aId,kind:"authority",authority,tone,count:group.length,title:names[authority],
      sub:"Проверок · "+group.length,x:216,y:row+(sections.length-1)*38-2,w:181,h:70});
    edges.push(["base",aId]);
    for (const section of sections) {
      const matches=group.filter(k=>book.properties[book.rules[k].property_id].section===section);
      const id="topic"+row;
      nodes.push({id,kind:"section",tone,section,authority,title:sectionShort[section]||section,
        sub:"Свойств "+propIds(book,matches).length+"  ·  проверок "+matches.length,
        x:475,y:row,w:244,h:66});
      edges.push([aId,id]);row+=76;
    }
    row+=10;
  }
  nodes.unshift({id:"base",kind:"root",title:"Каталог правил",sub:"Свойств · "+propIds(book,keys).length,
    x:0,y:row/2-72,w:161,h:124});
  return {nodes,edges};
}

function variantName(r) {
  if (r.kind==="formula") return r.label;
  if (r.kind==="reporting") return r.scope_label+" · "+r.document;
  return r.scope_label;
}
function variantSub(r) {
  return r.bound?r.code+" "+r.bound+" %":r.kind==="formula"?r.scope_label:r.title;
}
export function branches(book,keys,selected) {
  const rule=book.rules[selected],pid=rule.property_id,p=book.properties[pid];
  const options=keys.filter(k=>book.rules[k].property_id===pid);
  const page=Math.max(0,Math.floor(options.indexOf(selected)/6));
  const subset=options.slice(page*6,page*6+6);
  const nodes=[{id:"principle",kind:"property",title:p.title,sub:"Вариантов проверки · "+options.length,
    x:174,y:0,w:372,h:104}],edges=[];
  const sy=172;
  // A single row per layer avoids routing paths through another variant.
  const layout=subset.length>3?"split":"line";
  if (layout==="split") {
    Object.assign(nodes[0],{x:0,y:Math.round((subset.length*91-128)/2),w:204,h:132});
  }
  subset.forEach((key,i)=>{
    const r=book.rules[key];
    const box=layout==="split"?{x:270,y:i*91,w:224,h:80}:
      {x:360-subset.length*121+i*242+10,y:sy,w:222,h:99};
    nodes.push({id:key,key,kind:"variant",title:variantName(r),sub:variantSub(r),tone:color(r),...box,active:key===selected});
    edges.push(["principle",key]);
  });
  const targets=[
    {id:"doc",kind:"source",title:rule.document,sub:"Пункт · "+rule.clause},
    {id:"inputs",kind:"fields",title:"Входные поля",sub:rule.fields.join(" · ")},
    {id:"run",kind:"sample",title:"Учебный пример",sub:"Сравнить до и после"}];
  for (const [i,n] of targets.entries()) {
    const box=layout==="split"?{x:560,y:(subset.length*91-346)/2+i*122,w:184,h:103}:
      {x:i*250,y:372,w:220,h:106};
    nodes.push({...n,...box,tone:["amber","blue","green"][i]});
    edges.push([selected,n.id]);
  }
  return {nodes,edges,page,options,vertical:layout==="line"};
}

export function dependencyScene(book,keys,selected) {
  const visible=new Set(keys),seen=new Map([[selected,0]]);
  for (const [dir,sign] of [["before",-1],["after",1]]) {
    const order=[selected];
    for (const id of order) for (const k of book.rules[id][dir]) {
      if (!visible.has(k)||seen.has(k)) continue;
      seen.set(k,seen.get(id)+sign);order.push(k);
    }
  }
  const nodes=[],edges=[],layers=new Map();
  for (const [key,i] of seen) {
    if (!layers.has(i)) layers.set(i,[]);
    layers.get(i).push(key);
  }
  for (const [i,group] of layers) {
    for (const [j,key] of group.entries()) {
      const r=book.rules[key],p=book.properties[r.property_id];
      nodes.push({id:key,key,kind:key===selected?"focus":"calc",active:key===selected,title:p.title,
        sub:r.label,tone:color(r),x:(j-(group.length-1)/2)*272,y:i*145,w:244,h:105});
      for (const k of r.after) if (seen.has(k)) edges.push([key,k]);
    }
  }
  return {nodes,edges,vertical:true};
}

export function ticketScene(ticket,offset=0) {
  const subset=ticket.conditions.slice(offset,offset+7),h=Math.max(0,subset.length-1)*98/2;
  const nodes=[{id:"day",kind:"scope",title:"Срез данных",sub:ticket.day?period(ticket.day):"Вся витрина",
    x:0,y:h-10,w:159,h:100,tone:"blue"},
    {id:"conflict",kind:"conflict",title:ticket.reason==="review"?"Нужна сверка":"Конфликт",sub:"Проверить условия вместе",
      x:507,y:h-29,w:176,h:132,tone:"amber"}],edges=[];
  for (const [i,value] of subset.entries()) {
    const id="cond"+i;
    const type={rows:"Строки",null_share:"Доля NULL, %",value:"Значение поля",sum:"Сумма полей"}[ticket.kind];
    nodes.push({id,kind:"condition",title:(type||"Условие")+" · "+(i+offset+1),sub:value,tone:"green",x:229,y:i*98,w:211,h:80});
    edges.push(["day",id],[id,"conflict"]);
  }
  return {nodes,edges};
}

export function atlasClient(api,deny) {
  const channels=new Map();
  function cancel(name){channels.get(name)?.abort();channels.delete(name);}
  function clear(){for (const name of channels.keys()) cancel(name);}
  async function request(name,url,body,show,failed=()=>{}) {
    cancel(name);
    const c=new AbortController();
    channels.set(name,c);
    try {
      const value=await api(url,body,c.signal);
      if (!c.signal.aborted) show(value);
    } catch (e) {
      if (c.signal.aborted) return;
      if (e.status===401||e.status===403) {clear();deny();}
      else failed(e);
    } finally {if (channels.get(name)===c) channels.delete(name);}
  }
  return {clear,cancel,request};
}

const labelBasis={form:"Структура формы",derived:"Производный расчёт",direct:"Прямое требование",
  interpretation:"Интерпретация",benchmark:"Ориентир",threshold:"Проверка порога"};
const statuses={open:"Новое",reviewing:"На проверке",check_scope:"Сверить периметр",check_units:"Сверить единицы",
  check_edition:"Сверить редакцию",compatible:"Совместимо",escalated:"Передано эксперту"};
const testStatus={within:"Совпадение",outside:"Расхождение",missing:"Не хватает данных",invalid:"Несопоставимые данные",
  review:"Сверить вручную",rounding:"Возможное округление"};
const methodNames={sum:"Сумма",threshold:"Порог",min:"Минимум",max:"Максимум",positive:"Положительная разность",
  negative:"Знак",positive_sign:"Знак",zero:"Нулевое значение",exclusive:"Взаимное исключение",reserve:"Резерв",
  difference:"Разность",payment:"Срок предъявления",mpl:"Состав выдач",rub:"Целые рубли",equal:"Равенство",completeness:"Полнота"};

function caption(txt){return make("span","dg-eyebrow",txt);}
function fold(title,open=false){
  const n=make("details","atlas-fold");
  n.open=open;n.append(make("summary","",title));return n;
}
function link(title,url){
  const safe=trusted(url);
  if (!safe) return make("span","dg-note",title);
  const a=make("a","atlas-source-link",title+" ↗");
  a.href=safe;a.target="_blank";a.rel="noopener noreferrer";return a;
}
function labelled(label,value,cls=""){
  const row=make("div","atlas-row "+cls);
  row.append(make("span","",label),make("strong","",value));return row;
}

export function setupAtlas({api,message}) {
  const ui=k=>document.getElementById("atlas-"+k);
  const dialog=ui("dialog"),screen=ui("screen"),world=ui("world"),panel=ui("info"),list=ui("list");
  const tabs=["overview","focus","deps","tickets"];
  const layer=svgNode("svg",{class:"dg-wires","aria-hidden":"true"});
  let book=null,all=[],visible=[],tickets=[],tree={nodes:[],edges:[]},elements=[],mode="overview",active,ticketId;
  let section="",authority="",ranked=[],timer,conditionsPage=0,queueReady=false;
  const camera=createScene(screen,world,ui("zoom"),()=>tree.nodes);
  const gate=atlasClient(api,deny);
  function note(text){ui("note").textContent=text;}
  function deny(){
    clear();
    for(const id of ["rule-support","rule-support-link"]) document.getElementById(id).hidden=true;
    document.getElementById("rule-queue").replaceChildren();
    message("Доступ к кабинету поддержки изменился.",true);
  }
  function forget(){
    gate.clear();clearTimeout(timer);
    book=null;all=[];visible=[];tickets=[];active=null;ticketId=null;ranked=[];tree={nodes:[],edges:[]};elements=[];
    section=authority="";mode="overview";conditionsPage=0;
    for(const id of ["world","stats","scope","info","list","authorities","pages","count","note","no-data","hint"])
      ui(id).replaceChildren();
    layer.replaceChildren();ui("query").value=ui("standard").value=ui("day").value="";
    ui("tickets").textContent="Обращения";ui("no-data").hidden=true;
  }
  function clear(){if(dialog.open) dialog.close();forget();}
  function open(id){
    forget();
    if(!dialog.open) dialog.showModal();
    ticketId=id;mode=id?"tickets":"overview";
    download();
  }
  function download(){
    const day=ui("day").value;
    clearTimeout(timer);
    gate.clear();
    queueReady=false;
    for (const id of tabs) ui(id).disabled=true;
    ui("tickets").textContent="Обращения";
    panel.replaceChildren();world.replaceChildren();list.replaceChildren();ui("stats").replaceChildren();
    ui("count").replaceChildren();ui("pages").replaceChildren();ui("authorities").replaceChildren();
    tree={nodes:[],edges:[]};elements=[];ranked=[];all=[];visible=[];book=null;tickets=[];
    note(day?"Срез на "+period(day):"Все периоды настройки");
    blank("Загружаю каталог…");
    const fail=()=>{blank("Не удалось получить каталог. Проверь доступ и обнови.");note("Нет подтверждённых данных.");};
    gate.request("list","support/atlas"+(day?"?day="+encodeURIComponent(day):""),undefined,data=>{
      if(!dialog.open) return;
      book=data;
      const scope=ui("scope"),old=scope.value;
      const choices=new Map(Object.values(book.rules).map(r=>[r.scope,r.scope_label]));
      scope.replaceChildren(new Option("Все периметры",""),...[...choices].map(([key,title])=>new Option(title,key)));
      if(choices.has(old)) scope.value=old;
      refresh();
      gate.request("queue","support/tickets",undefined,queue=>{
        tickets=queue.items;
        queueReady=true;
        ui("tickets").disabled=false;
        ui("tickets").textContent="Обращения · "+tickets.length;
        if(mode==="tickets") refresh();
      },()=>{
        if(mode==="tickets") blank("Очередь недоступна. Сбрось выбор и попробуй снова.");
        note("Не удалось проверить очередь поддержки.");
      });
    },fail);
  }
  function blank(text){
    const box=ui("no-data");box.hidden=false;
    box.replaceChildren(make("h3","",text));
    ui("hint").textContent="";
  }
  function filters(){
    return {authority,standard:ui("standard").value,scope:ui("scope").value};
  }
  function filterAuthority(a,topic="") {
    authority=a;section=topic;ranked=[];ui("query").value="";
    ui("scope").value=ui("standard").value="";
    mode="focus";active=null;refresh();
  }
  function search(){
    if(!book) return;
    clearTimeout(timer);gate.cancel("rank");
    mode="focus";active=null;ranked=[];
    refresh();
    const q=ui("query").value.trim();
    if(q.length<2) return;
    timer=setTimeout(()=>{
      const body={query:q,verify:false};
      for(const [k,v] of Object.entries({...filters(),day:ui("day").value})) if(v) body[k]=v;
      gate.request("rank","rules/search",body,result=>{
        if(mode!=="focus"||q!==ui("query").value.trim()) return;
        ranked=result.items.flatMap(x=>x.cases);
        const prior=active;
        const matches=eligible(book,{...filters(),section,query:q,ranked});
        if(!prior||prior!==matches[0]||matches.join()!==visible.join()) refresh();
      });
    },260);
  }
  function choose(key,target="focus") {
    if(!book.rules[key]) return;
    gate.cancel("rank");clearTimeout(timer);
    active=key;mode=target;
    if(!visible.includes(key)) {
      ui("query").value="";section="";ranked=[];
      if(!all.includes(key)){authority="";ui("standard").value=ui("scope").value="";}
    }
    refresh();
  }
  function navigation() {
    const groups=ui("authorities");
    groups.replaceChildren();
    for (const [k,v] of [["","Все"],["cbr","ЦБ РФ"],["minfin","Минфин"],["fns","ФНС"],["basel","Basel"]]) {
      const btn=button(v,"",()=>filterAuthority(k));btn.setAttribute("aria-pressed",String(k===authority));groups.append(btn);
    }
    const ids=propIds(book,visible);
    list.replaceChildren();
    if(mode==="tickets") {
      ui("count").textContent="Обращения · "+tickets.length;
      for(const t of tickets) {
        const card=button("","atlas-choice",()=>{ticketId=t.id;conditionsPage=0;refresh();});
        card.setAttribute("aria-pressed",String(t.id===ticketId));
        card.append(make("strong","","№ "+t.id.slice(0,8)+" · "+(statuses[t.status]||"Статус уточняется")),
          make("small","",t.day?period(t.day):"Вся витрина"));
        list.append(card);
      }
      return;
    }
    ui("count").replaceChildren(make("span","","Свойств · "+ids.length));
    if (section) ui("count").append(button(shorten(sectionShort[section]||section,20)+" ×","dg-link",
      ()=>{section="";refresh();},"Снять фильтр · "+section));
    const ordered=ui("query").value.trim()?ids:ids.slice().sort((a,b)=>Number(book.properties[a].number)-Number(book.properties[b].number));
    for (const pid of ordered) {
      const p=book.properties[pid],options=visible.filter(k=>book.rules[k].property_id===pid);
      const n=button("","atlas-choice",()=>choose(options[0]));
      n.dataset.pid=pid;
      n.setAttribute("aria-pressed",String(mode!=="overview"&&pid===book.rules[active]?.property_id));
      n.append(make("strong","",p.title),make("small","",(sectionShort[p.section]||p.section)+" · "+options.length));
      list.append(n);
    }
    const current=list.querySelector('[aria-pressed="true"]');
    if(current&&current.offsetTop>list.scrollTop+list.clientHeight-64) list.scrollTop=current.offsetTop-70;
    if(current&&current.offsetTop<list.scrollTop) list.scrollTop=current.offsetTop;
  }
  function stats(){
    const n=ui("stats");n.replaceChildren();
    for (const [label,total] of [["Свойств",propIds(book,visible).length],["Проверок",visible.length],
      ["Примеров",visible.reduce((n,k)=>n+book.rules[k].examples.length,0)]]) n.append(labelled(label,total));
  }

  function refresh() {
    if (!book) return;
    gate.cancel("case");
    gate.cancel("archive");
    all=eligible(book,filters());
    visible=eligible(book,{...filters(),section,query:ui("query").value,ranked});
    if(!visible.includes(active)) active=visible[0];
    if(queueReady&&!ticketId) ticketId=tickets[0]?.id;
    const r=book.rules[active];
    for (const id of tabs) {
      ui(id).setAttribute("aria-pressed",String(mode===id));
      ui(id).disabled=id==="tickets"?!queueReady:(id==="focus"||id==="deps")&&!r;
    }
    const queue=mode==="tickets";
    ui("stats").hidden=queue;
    for(const id of ["authorities","query","filters"]) ui(id).hidden=queue;
    ui("day").disabled=queue;
    stats();navigation();
    ui("pages").replaceChildren();ui("no-data").hidden=true;
    world.replaceChildren();panel.replaceChildren();panel.scrollTop=0;
    note(queue?"Условия из очереди поддержки · без данных клиента":book.day?"Настройки на "+period(book.day):
      "Периоды относятся к настройкам проверок. Сроки действия актов сверяй с источниками.");
    if (!r&&!queue) {
      blank("Нет проверок для выбранных условий");
      panel.append(versionHistory());
      panel.append(make("h3","","Уточни выбор"),make("p","dg-note","Попробуй другую дату, формулировку или периметр. За пределами проверенных периодов результаты не переносятся."));
      return;
    }
    if (queue) {
      if(!queueReady) {blank("Загружаю обращения…");return;}
      const t=tickets.find(x=>x.id===ticketId);
      if(!t) {blank(ticketId?"Обращение недоступно. Выбери другое в списке.":"Обращений пока нет");return;}
      tree=ticketScene(t,conditionsPage);
      stepper(t.conditions.length,conditionsPage,7,move=>{conditionsPage=move;refresh();});
      ui("hint").textContent="X1 и X2 — условные обозначения. Сопоставь ограничения для одного среза.";
      showTicket(t);
    } else if(mode==="overview") {
      tree=overview(book,visible);
      ui("hint").textContent="Выбери регулятора или раздел. Узлы можно перемещать.";
      summary();
    } else if(mode==="focus") {
      tree=branches(book,all,active);
      stepper(tree.options.length,tree.page*6,6,i=>choose(tree.options[i]));
      ui("hint").textContent="Выбери вариант проверки, документ, поля или пример.";
      inspect(r);
    } else {
      tree=dependencyScene(book,all,active);
      ui("hint").textContent=tree.nodes.length>1?"Стрелки ведут от входных расчётов к зависимым итогам.":
        "Для этой проверки прямых зависимостей между расчётами не установлено.";
      inspect(r);
    }
    draw();
  }
  function stepper(total,start,step,move){
    if (total<=step) return;
    const prev=button("‹","dg-icon-btn",()=>move(start-step),"Предыдущая группа");
    const next=button("›","dg-icon-btn",()=>move(start+step),"Следующая группа");
    prev.disabled=!start;next.disabled=start+step>=total;
    ui("pages").append(prev,make("span","",(start+1)+"–"+Math.min(total,start+step)+" из "+total),next);
  }
  function visit(n) {
    if(n.kind==="authority"||n.kind==="section") filterAuthority(n.authority,n.section);
    else if(n.key) choose(n.key,mode);
    else if(n.kind==="root") switchTab("focus");
    else if(n.kind==="sample") ui("probe")?.click();
    else {
      const target=panel.querySelector('[data-section="'+n.kind+'"]');
      if (target) {target.open=true;target.scrollIntoView({block:"nearest"});}
    }
  }
  function connectors(){
    const boxes=new Map(tree.nodes.map(n=>[n.id,n]));
    layer.replaceChildren();
    for(const [a,b] of tree.edges) {
      const s=boxes.get(a),t=boxes.get(b);
      if(!s||!t) continue;
      const x1=s.x+s.w/2,y1=s.y+s.h/2,x2=t.x+t.w/2,y2=t.y+t.h/2;
      const vertical=tree.vertical&&Math.abs(y2-y1)>1;
      const sign=Math.sign(vertical?y2-y1:x2-x1)||1;
      const p=vertical?{x:x1,y:y1+sign*s.h/2}:{x:x1+sign*s.w/2,y:y1};
      const q=vertical?{x:x2,y:y2-sign*t.h/2}:{x:x2-sign*t.w/2,y:y2};
      const y=(p.y+q.y)/2;
      const d=vertical?`M ${p.x} ${p.y} C ${p.x} ${y}, ${q.x} ${y}, ${q.x} ${q.y}`:wire(p,q).d;
      const activePath=s.active||t.active||mode==="overview"||mode==="tickets";
      const tint=mode==="overview"?t.tone:mode==="tickets"?"amber":"green";
      const group=svgNode("g",{class:"atlas-wire tint-"+tint+(activePath?" active":"")});
      const arrow=svgNode("path",{class:"atlas-arrow",d:"M -6 -3 L 0 0 L -6 3",
        transform:`translate(${q.x} ${q.y}) rotate(${vertical?90*sign:sign===1?0:180})`});
      group.append(svgNode("path",{d}),svgNode("circle",{cx:p.x,cy:p.y,r:3.3}),arrow);
      layer.append(group);
    }
  }
  function place(n,el){el.style.transform=`translate(${n.x}px,${n.y}px)`;}
  function draw(){
    const badge={root:"Обзор",property:"Свойство",source:"Источник",fields:"Данные",sample:"Проверка",
      focus:"В фокусе",conflict:"Обращение"};
    elements=tree.nodes.map(n=>{
      const cls="dg-node atlas-box atlas-"+n.kind+" tint-"+(n.tone||"green")+(n.active?" active":"");
      const b=button("",cls,()=>visit(n),n.title+" · "+n.sub);
      b.style.width=n.w+"px";b.style.height=n.h+"px";
      place(n,b);
      if (badge[n.kind]) b.append(make("span","atlas-caption",badge[n.kind]));
      if (n.kind==="authority") b.append(make("b","atlas-badge",{cbr:"ЦБ",minfin:"МФ",fns:"ФНС",basel:"B"}[n.authority]));
      if (n.kind==="section") b.append(icon("rows"));
      const block=make("span","atlas-text");
      block.append(make("strong","",n.title),make("small","",n.sub));
      b.append(block);
      b.onpointerdown=e=>{
        const {x,y}=n,k=camera.scale;
        gesture(e,{move:(dx,dy)=>{
          n.x=x+dx/k;n.y=y+dy/k;place(n,b);connectors();
        },stop:()=>{n.x=x;n.y=y;place(n,b);connectors();}});
      };
      return b;
    });
    world.replaceChildren(layer,...elements);connectors();camera.fit();
  }
  function versionHistory(key){
    const root=fold(key?"Архив этой проверки":"Архив встроенных проверок");
    root.dataset.section="archive";
    const body=make("div","atlas-archive");
    const note=make("p","dg-note","Версии программы. Юридический срок действия проверяй по самому акту.");
    const more=button("Показать ещё","dg-alt",load);
    more.hidden=true;
    root.append(note,body,more);
    let before;
    function load(){
      const params=new URLSearchParams();
      if(key) params.set("key",key);
      if(book.day) params.set("day",book.day);
      if(before) params.set("before",before);
      more.hidden=true;
      const progress=make("p","dg-note","Загрузка…");
      body.append(progress);
      gate.request("archive","support/atlas/archive?"+params,undefined,result=>{
        progress.remove();
        if(!root.open||!root.isConnected) return;
        if(!result.items.length&&!before) body.append(make("p","dg-note","Для этого выбора пока нет прежних версий."));
        for(const v of result.items){
          const item=make("article");
          const cause=v.reason==="revised"?"Есть новая версия":"Исключена из прежней сборки";
          item.append(caption(cause),make("strong","",v.title),
            link(v.document+" · "+v.clause,v.url),make("p","",v.statement),
            labelled("Период",periodText(v)),
            labelled("В архиве с",new Date(v.archived_at).toLocaleDateString("ru")),
            make("p","dg-note","Поля · "+v.fields.join(", ")),
            make("p","dg-note","Проверки · "+v.checks.map(k=>methodNames[k]||k).join(", ")));
          if(v.expression) item.append(make("p","",v.expression));
          if(v.bound!=null) item.append(labelled("Граница",String(v.bound)+"%"));
          const chain=make("p","dg-note","Версия · "+v.revision.slice(0,12)+
            (v.successor?" → "+v.successor.slice(0,12):""));
          chain.title=v.revision+(v.successor?" → "+v.successor:"");
          item.append(chain);
          body.append(item);
        }
        before=result.before;
        more.hidden=!before;
      },()=>{
        progress.textContent="Не удалось загрузить версии. Открой раздел заново.";
      });
    }
    root.ontoggle=()=>{
      if(!root.isConnected) return;
      gate.cancel("archive");
      body.replaceChildren();more.hidden=true;before=null;
      if(root.open) load();
    };
    return root;
  }
  function summary(){
    const header=make("div","atlas-summary");
    header.append(caption("Встроенный каталог"),make("h3","","От требования к проверке"),
      make("p","","Свойство описывает, что должно выполняться. Вариант проверки уточняет поля, методику, периметр и дату."));
    panel.append(header);
    const heading=make("h3","","По источникам");
    panel.append(heading);
    for(const a of authorityOrder){
      const ids=visible.filter(k=>book.rules[k].authority===a);
      if(!ids.length) continue;
      const card=button("","atlas-metric tint-"+color(book.rules[ids[0]]),()=>filterAuthority(a));
      const bar=make("progress");
      bar.max=visible.length;bar.value=ids.length;bar.setAttribute("aria-label",names[a]);
      card.append(labelled(names[a],ids.length),bar);
      panel.append(card);
    }
    const help=make("div","atlas-caution");
    help.append(make("strong","","Как читать охват"),
      make("p","","Показаны варианты, для которых в DataGuard есть методика и пример. Каталог не подтверждает полноту законодательства."),
      make("p","","Для российского периметра сверяй требования ЦБ отдельно. Basel показан как ориентир."));
    panel.append(help);
    panel.append(versionHistory());
    const key=visible.find(k=>book.rules[k].property_id==="profits.net");
    if(key) panel.append(button("Разобрать чистую прибыль →","dg-alt",()=>choose(key,"deps")));
  }
  function showTicket(t) {
    panel.append(caption("Обращение · "+t.id.slice(0,8)),make("h3","",t.reason==="review"?"Сверить трактовку":"Проверить совместимость"),
      labelled("Статус",statuses[t.status]||"Уточняется"),labelled("Дата",t.day?period(t.day):"Вся витрина"));
    if(t.valid_from&&t.valid_to) panel.append(labelled("Общий период","["+t.valid_from+", "+t.valid_to+")"));
    panel.append(make("p","atlas-caution","Связь с конкретным нормативом не подтверждена. Не назначай источник только по похожему порогу."),
      make("strong","","Что проверить"));
    const steps=make("ol","atlas-steps");
    for(const text of ["Совпадают ли объект, отчётная дата и область действия?","Одинаковы ли единицы и знак сравнения?",
      "Действуют ли обе редакции на этом срезе?"]) steps.append(make("li","",text));
    panel.append(steps,make("p","dg-note","Действующие проверки продолжаются. Статус можно изменить в очереди поддержки."),
      button("Вернуться к заявке","dg-alt",()=>{
        dialog.close();
        const item=[...document.querySelectorAll("#rule-queue article")].find(n=>n.dataset.ticketId===t.id);
        item?.scrollIntoView({block:"center"});item?.querySelector("select")?.focus({preventScroll:true});
      }));
  }

  function inspect(r) {
    const p=book.properties[r.property_id];
    const title=make("div","atlas-summary");
    title.append(caption(names[r.authority]+"  /  Свойство "+p.number),
      make("h3","",p.title),make("p","",p.description||p.statement));
    panel.append(title,make("span","atlas-signal "+r.signals,reaction[r.signals]||"Сверить трактовку"));
    const test=make("section","atlas-method");
    test.append(caption("Вариант проверки"),make("h3","",r.scope_label),make("p","",r.method));
    if(r.bound||r.expression||r.kind==="formula") test.append(make("code","",r.expression||r.label));
    panel.append(test,labelled("Основание",labelBasis[r.basis]||"Методика"),labelled("Период настройки",periodText(r)));
    if(r.report_dates?.length) panel.append(labelled("Отчётные даты",r.report_dates.map(period).join(", ")));
    const ref=fold("Источник и пункт",true);
    ref.dataset.section="source";
    ref.append(link(r.document,r.url),make("p","","Пункт · "+r.clause));
    if (r.order) ref.append(link(r.order,r.order_url));
    for(const [i,url] of (r.extra_urls||[]).entries()) ref.append(link("Дополнительный источник · "+(i+1),url));
    if (r.edition&&/^[a-f0-9]{64}$/.test(r.edition)){
      const digest=make("p","dg-note","Версия источника · "+r.edition.slice(0,12));
      digest.title=r.edition;ref.append(digest);
    } else if (r.edition) ref.append(make("p","dg-note",r.edition));
    const fields=fold("Что проверяется · "+r.fields.length);
    fields.dataset.section="fields";
    fields.append(make("p","",p.grain),make("p","dg-note",r.checks.map(k=>methodNames[k]||k).join(" · ")));
    for (const [k,v] of Object.entries(r.mapping)) fields.append(labelled(k,v.join(", ")));
    fields.append(make("p","dg-note","Версия · "+r.revision.slice(0,12)));
    panel.append(ref,fields,versionHistory(active));
    const reasoning=fold("Как проверить причину");
    reasoning.append(make("p","",r.review));
    const related=all.filter(k=>k!==active&&book.rules[k].property_id===r.property_id);
    for(const k of related) {
      const row=book.rules[k];
      reasoning.append(button(variantName(row)+" →","dg-link",()=>choose(k)));
    }
    const deps=[...r.before,...r.after].filter(k=>all.includes(k));
    if (deps.length) reasoning.append(button("Связанные расчёты · "+deps.length,"dg-alt",()=>switchTab("deps")));
    if(r.authority==="cbr"||r.authority==="basel"){
      const other=r.authority==="cbr"?"basel":"cbr";
      const compare=Object.keys(book.rules).filter(k=>book.rules[k].authority===other&&book.rules[k].product===r.product);
      if(compare.length){
        reasoning.append(make("p","dg-note","Близкая тема · "+names[other]+". Методики и периметры могут различаться. Переход сбросит фильтры, сохранив дату."));
        for(const pid of propIds(book,compare)) reasoning.append(button(book.properties[pid].title+" ↗","dg-link",
          ()=>choose(compare.find(k=>book.rules[k].property_id===pid))));
      }
    }
    panel.append(reasoning);
    const example=make("div","atlas-case");
    const btn=button("Проверить на примере","dg-action",()=>probe());
    btn.id="atlas-probe";
    const select=make("select");select.setAttribute("aria-label","Учебный пример");
    for (const [i,s] of r.examples.entries()) select.add(new Option(s.number+" · "+period(s.day),String(i)));
    select.hidden=r.examples.length<2;
    select.value="0";
    select.onchange=()=>{gate.cancel("case");btn.disabled=false;output.replaceChildren();};
    const output=make("div","atlas-case-result");
    output.setAttribute("aria-live","polite");
    example.append(caption("Синтетические данные"),select,btn,output);
    panel.append(example);
    async function probe(){
      const thumb=r.examples[Number(select.value)];
      if(!thumb) return;
      btn.disabled=true;
      output.replaceChildren(make("small","","Сравниваю два набора значений…"));
      await gate.request("case","support/atlas/probe",{key:active,number:thumb.number,revision:r.revision},value=>{
        btn.disabled=false;
        if(!value.synthetic||value.before.revision!==r.revision||value.after.revision!==r.revision) {
          output.replaceChildren(make("p","","Версия изменилась. Открой граф заново."));return;
        }
        const table=make("table"),tr=table.createTHead().insertRow(),body=table.createTBody();
        for(const label of ["Поле","Исходно","Затем"]) tr.append(make("th","",label));
        for(const col of value.columns) {
          const line=body.insertRow();
          if(col.before!==col.after) line.className="changed";
          const cell=line.insertCell();cell.textContent=col.label;cell.title=col.field;
          line.insertCell().textContent=col.before;
          line.insertCell().textContent=col.after;
        }
        const result=make("div","atlas-impact");
        result.append(make("strong","",testStatus[value.before.status]+" → "+testStatus[value.after.status]),
          make("p","",value.reason));
        output.replaceChildren(make("small","","Пример "+value.number+" · "+period(value.day)+" · "+value.unit),
          make("p","",value.story),table,result);
        if(value.before.status!=="within"||value.expected!==value.after.status)
          output.append(make("p","atlas-caution","Результат отличается от ожидаемого. Проверь редакцию и методику."));
        example.scrollIntoView({block:"nearest"});
      },()=>{btn.disabled=false;output.replaceChildren(make("p","","Не удалось пересчитать пример. Обнови каталог."));});
    }
  }
  function switchTab(id) {
    if (!book) return;
    clearTimeout(timer);
    gate.cancel("rank");
    mode=id;
    if(id==="overview"){authority=section=ui("query").value=ui("standard").value=ui("scope").value="";ranked=[];}
    refresh();
  }
  for(const id of tabs) ui(id).onclick=()=>switchTab(id);
  ui("open").onclick=()=>open();
  ui("query").oninput=search;
  ui("scope").onchange=ui("standard").onchange=()=>{section="";search();};
  ui("close").onclick=()=>dialog.close();
  ui("arrange").onclick=refresh;
  ui("day").onchange=()=>{if(mode==="tickets") mode="overview";download();};
  ui("reset").onclick=()=>{forget();download();};
  function verifyAccess(){
    if(dialog.open) gate.request("access","support/access",undefined,result=>{
      if(result.staff!==true) deny();
    },deny);
  }
  window.addEventListener("focus",verifyAccess);
  document.addEventListener("visibilitychange",()=>{if(!document.hidden) verifyAccess();});
  dialog.addEventListener("close",()=>{if (!dialog.open) forget();});
  return {open,clear};
}
