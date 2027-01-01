import { sourceURL } from "./discovery.mjs";
import { publicLink } from "./finance.mjs";
import { showStoredMethod } from "./internal_reports.mjs";

export function publicSource(url) {
  return sourceURL({url}) || publicLink(url);
}

const authorities = ["basel","cbr","minfin"];
const names = {commercial:"Коммерческая организация",budget:"Бюджетное учреждение",autonomous:"Автономное учреждение"};
const outcomes = {pass:"Условие выполнено",breach:"Отклонение",unknown:"Без оценки",review:"Нужна сверка"};

export function setupRegulatory({view,source,api,perform,refresh}) {
  const field = id => view.getElementById("reg-"+id);
  const editor=field("editor"), scope=field("scope"), key=field("key"), org=field("org"), day=field("day");
  const confirm=field("confirm"), preview=field("preview"), interval=field("interval"), note=field("note");
  const search=field("search");
  let active=null, generation=0, cards=[], issuer="", selected=null, draft=null;
  function add(parent, tag, text="", cls="") {
    const child=view.createElement(tag);
    child.textContent=text; child.className=cls; parent.append(child);
    return child;
  }
  function options(control, choices, placeholder) {
    control.replaceChildren(...[["",placeholder],...choices].map(([value,label])=>{
      const option=view.createElement("option");option.value=value;option.textContent=label;return option;
    }));
  }
  function valid(id) {
    const src=source();
    return id===generation && active && editor.open && !editor.hidden &&
      active.id===src?.id && active.table===src?.table;
  }
  function invalidate() {
    generation++; draft=null;
    field("result").hidden=true;
    field("checks").replaceChildren();field("replacement").replaceChildren();
    field("outcome").textContent=field("detail").textContent=note.textContent="";
    confirm.disabled=true; interval.disabled=false;
    preview.disabled=!selected || !day.value || Boolean(selected.organizations.length&&!org.value);
  }
  function clearCard() {
    selected=null;
    field("policy").hidden=field("organization").hidden=true;
    field("reference").removeAttribute("href");
    day.removeAttribute("min");day.removeAttribute("max");
    org.replaceChildren();
    invalidate();
  }
  function showReference() {
    if(!selected)return;
    const current=selected.edition_url && day.value >= "2027-01-01";
    const href=publicSource(current?selected.edition_url:selected.url);
    field("reference").removeAttribute("href");
    if(href)field("reference").href=href;
    const edition=selected.edition_url && day.value ? (current?" · 01.01.2027":" · 19.12.2026") : "";
    field("reference").textContent=selected.document+" · "+selected.clause+edition+(href?" ↗":"");
  }
  function reset() {
    search.value="";
    editor.open=false;editor.hidden=true;active=null;issuer="";day.value="";
    field("controls").hidden=true;interval.value="3600";scope.replaceChildren();key.replaceChildren();
    for (const id of authorities) {
      field(id).setAttribute("aria-pressed","false");
      field(id).disabled=true;
    }
    clearCard();
  }
  editor.ontoggle=async()=>{
    if(!editor.open || editor.hidden) { clearCard();active=null;field("controls").hidden=true;return; }
    const src=source();
    if (!src) return;
    active={id:src.id,table:src.table};
    clearCard();
    const id=generation;
    for (const name of authorities) {
      field(name).disabled=true;
      field(name).setAttribute("aria-pressed","false");
    }
    note.textContent="Загружаю проверенные условия…";
    try {
      const current=await api("rules/regulatory");
      if(!valid(id))return;
      cards=current;
      for(const name of authorities){
        const n=cards.filter(x=>x.authority===name).length;
        field(name+"-count").textContent="Вариантов · "+n;
        field(name).disabled=!n;
      }
      note.textContent="";
    } catch(e){if(valid(id))note.textContent=e.message;}
  };
  for (const name of authorities) field(name).onclick=()=>{
    if(!valid(generation)||field(name).disabled) return;
    issuer=name;clearCard();
    for(const id of authorities) field(id).setAttribute("aria-pressed",String(name===id));
    field("controls").hidden=false;
    search.value="";
    search.oninput();
  };
  function matching(){
    const terms=search.value.toLowerCase().trim().split(/\s+/);
    return cards.filter(x=>x.authority===issuer&&terms.every(word=>
      [x.title,x.expression,x.key,x.document,x.clause,x.group,...x.fields].join(" ").toLowerCase().includes(word)));
  }
  search.oninput=()=>{
    const groups=new Map(matching().map(x=>[x.scope,x.group])), previous=scope.value;
    options(scope,groups,"Выберите периметр");
    if(groups.has(previous))scope.value=previous;
    else if(groups.size===1)scope.value=groups.keys().next().value;
    scope.oninput();
    if(!groups.size)note.textContent="Нет совпадений. Попробуйте другое название или код.";
  };
  scope.oninput=()=>{
    clearCard();
    const rows=matching().filter(x=>x.scope===scope.value);
    options(key,rows.map(x=>[x.key,x.title===x.expression?x.title:x.expression+" · "+x.title]),"Выберите условие");
    key.disabled=!rows.length;
  };
  key.oninput=()=>{
    clearCard();
    selected=cards.find(x=>x.key===key.value&&x.authority===issuer&&x.scope===scope.value);
    if(!selected)return;
    const c=selected;
    options(org,c.organizations.map(k=>[k,names[k]]),"Выберите организацию");
    field("organization").hidden=!c.organizations.length;
    const last=new Date(c.valid_to+"T00:00:00Z");
    last.setUTCDate(last.getUTCDate()-1);
    day.min=c.valid_from;day.max=last.toISOString().slice(0,10);
    field("period").textContent="Проверенные даты · "+(c.report_dates?.join(", ")||day.min+" — "+day.max);
    field("expression").textContent=c.expression;
    showReference();
    field("review").textContent=c.review+(issuer==="basel"?" Ориентир Basel оценивается отдельно от требований ЦБ РФ.":"");
    field("inputs").textContent="Поля · "+c.fields.join(", ")+(c.kind==="threshold"?" · unit = pct, 8% запишите как 8":
      c.kind==="publication"?" · scope = "+c.perimeter+" · unit = "+c.unit:"");
    field("policy").hidden=false;
    invalidate();
  };
  day.oninput=()=>{showReference();invalidate();};
  org.oninput=invalidate;
  preview.onclick=()=>perform(async()=>{
    if(!valid(generation)||preview.disabled||!selected||!day.reportValidity())return;
    if(selected.report_dates&&!selected.report_dates.includes(day.value)){
      note.textContent="Выберите одну из указанных отчётных дат.";return;
    }
    invalidate();
    const id=generation, body={...active,key:selected.key,day:day.value};
    if(selected.organizations.length)body.organization=org.value;
    try {
      const answer=await api("rules/regulatory",body);
      if(!valid(id))return;
      const r=answer.result;
      field("outcome").textContent=outcomes[r.status]+" · "+answer.scope;
      field("detail").textContent=r.detail;
      for(const check of r.checks){
        const detail=check.margin_pp!=null?"Факт "+check.value_pct+"% · запас "+check.margin_pp+" п.п.":
          check.summary||("Совпало "+check.passed+" · расхождений "+check.failed+" · без оценки "+check.unknown);
        add(field("checks"),"p",(check.title||check.formula)+" · "+detail);
      }
      if(answer.replacement) {
        const previous=answer.replacement;
        if(previous.method)showStoredMethod(field("replacement"),previous.method,add);
        add(field("replacement"),"p","Предыдущая редакция №"+previous.edition+" останется в истории. Открытых инцидентов — "+
          previous.incidents+". Они получат отметку о смене редакции. Интервал и пауза сохранятся.");
        interval.disabled=true;interval.value=String(previous.interval);
      }
      draft=answer.token?answer:null;
      confirm.disabled=!draft;
      confirm.textContent=answer.replacement?(answer.replacement.paused?"Выбрать редакцию и оставить на паузе":
        "Выбрать редакцию и пересчитать"):"Включить мониторинг";
      field("result").hidden=false;
      if(!draft)note.textContent="Исправьте неполные данные и повторите проверку.";
    } catch(e){if(valid(id))note.textContent=e.message;}
  },"Проверяю выбранный срез…");
  confirm.onclick=()=>perform(async()=>{
    if(!draft||confirm.disabled||!valid(generation)||!interval.reportValidity())return;
    const id=generation, token=draft.token, replace_method=Boolean(draft.replacement);
    confirm.disabled=true;draft=null;
    try {
      const answer=await api("rules/confirm",{token,confirmed:true,boundary_ok:true,
        interval_seconds:Number(interval.value),replace_method});
      if(valid(id))note.textContent=answer.enabled?"Мониторинг включён. Статус доступен в разделе «Мои правила».":
        "Замена сохранена. Проверка остаётся на паузе.";
      await refresh();
    } catch(e){if(valid(id))note.textContent=e.message+" Повторите предпросмотр.";}
  },"Сохраняю выбранное условие…");
  reset();
  return {reset};
}
