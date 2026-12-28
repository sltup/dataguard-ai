// Each preview is bound to the source, regime, form and reporting period visible at that instant.
import {statementOptions, statementCSV} from "./custom_rules.mjs";

const standards={rsbu:"РСБУ",ifrs_ru:"МСФО · введено в РФ"};
const forms={balance:"Бухгалтерский баланс",profits:"Финансовые результаты",flow:"Движение денежных средств",
  links:"Связи форм и остатков",reporting:"Показатели и раскрытия",f0503737:"План ФХД · 0503737",vat:"НДС · раздел 3"};
const sections={rsbu:["balance","profits","flow","links","reporting"],ifrs_ru:["reporting"],
  budget:["f0503737"],tax:["vat"]};
const orgs={commercial:"Коммерческая",nonprofit:"НКО · целевые средства",budget:"Бюджетное учреждение",autonomous:"Автономное учреждение"};
const hints={
  vat:"Конец квартала 2026 года. Для плательщика НДС. Суммы в целых рублях. Строки 200 и 210 заполни явно, включая ноль.",
  f0503737:"Форма 0503737 за 2025 год. Укажи вид деятельности и графу строки, например r450_c9.",
  links:"Полные годовые формы · 31 декабря 2020–2026. Сравни итоговые графы в одном периметре. Нужны entity_id, date, unit и суммы со знаком в rXXXX или code и amount.",
  reporting:"31 декабря 2025 или 2026 года. Укажи начало периода, периметр и единицу отчёта. Выбери сверку, чтобы увидеть поля и условия применимости."
};
const hosts=new Set(["minfin.gov.ru","www.consultant.ru","www.garant.ru","legalacts.ru"]);
export function publicLink(source){
  try {
    const url=new URL(source);
    if(url.protocol==="https:"&&hosts.has(url.host)&&!url.username&&!url.password) return url.href;
  } catch { /* Leave untrusted URLs inactive. */ }
  return null;
}

function download(view,body,name){
  if(typeof body!=="string"||!body.startsWith("\uFEFFentity_id;")||body.length>65536)
    throw Error("Нет проверенного примера.");
  const url=URL.createObjectURL(new Blob([body],{type:"text/csv;charset=utf-8"}));
  try {
    const a=view.createElement("a");
    a.download=name; a.href=url; a.click();
  } finally { setTimeout(()=>URL.revokeObjectURL(url),1000); }
}

export function setupFinance({view,api,source,refresh,perform}){
  const field=id=>view.getElementById("finance-"+id);
  const editor=field("editor"),form=field("form"),org=field("org"),day=field("day"),link=field("link");
  const preview=field("preview"),confirm=field("confirm"),note=field("note");
  let revision=0,section="",choices=[],card=null,plan=null,active=null;
  const catalog=new Map();
  function isCurrent(id){
    const src=source();
    return id===revision && editor.open && !editor.hidden && active && active.id===src?.id && active.table===src?.table;
  }
  function options(select,values,prompt){
    const items=Object.entries(values);
    if (items.length!==1||select===link) items.unshift(["",prompt]);
    select.replaceChildren(...items.map(([value,text])=>{
      const o=view.createElement("option");o.value=value;o.textContent=text;return o;
    }));
  }
  function clearLink(key){
    field(key).removeAttribute("href");
    field(key).textContent="";
    field(key).hidden=true;
  }
  function showLink(key,url,label){
    clearLink(key);
    const href=publicLink(url);
    field(key).textContent=label+(href?" ↗":"");
    if (href) field(key).href=href;
    field(key).hidden=false;
  }
  function invalidate(){
    revision++;
    plan=null;
    confirm.disabled=true;
    field("result").hidden=true;
    field("findings").replaceChildren();
    clearLink("reference");
    for (const id of ["coverage","boundary","note"]) field(id).textContent="";
  }
  function clearChoices(){
    choices=[];card=null;preview.disabled=true;
    field("link-card").hidden=true;field("link-label").hidden=true;
    field("dictionary").open=false;
    field("columns").replaceChildren();
    clearLink("order");
    options(link,{},"Выбери сверку");
  }
  function release(){
    invalidate(); clearChoices();
    active=null;section="";
    field("controls").hidden=true;
    for (const id of ["scope","rsbu-count","ifrs_ru-count","hint"]) field(id).textContent="";
    for (const id of Object.keys(sections)){
      field(id).setAttribute("aria-pressed","false");
      field(id).disabled=true;
    }
    day.value="";org.replaceChildren();form.replaceChildren();
    field("interval").value="3600";
  }
  function reset(){
    release();
    editor.open=false;
    editor.hidden=true;
  }
  editor.ontoggle=async()=>{
    release();
    const src=source();
    if (!editor.open || editor.hidden || !src) return;
    active={id:src.id,table:src.table};
    const rev=revision;
    const scope=field("scope");
    scope.textContent="Определяю стандарты отчётности…";
    try {
      const survey=await api("rules/finance-scope",active);
      if (!isCurrent(rev)) return;
      const n=survey.counts;
      if (typeof survey.marked!=="boolean"||!["rsbu","ifrs_ru","unknown"].every(s=>Number.isSafeInteger(n[s])&&n[s]>=0))
        throw Error();
      const mixed=n.rsbu>0&&n.ifrs_ru>0;
      const info=!survey.marked?"Нет колонки стандарта. Выбери его вручную для всей витрины.":
        mixed?"В витрине два стандарта. Настрой и подтверди каждый мониторинг отдельно.":
        n.rsbu||n.ifrs_ru?"Выбери раздел и отчётную дату. Количество строк показано по всей витрине.":
        "Стандарт отчётности не определён. Проверь колонку reporting_standard.";
      scope.textContent=info+(survey.marked&&n.unknown?" Строк без распознанного стандарта — "+n.unknown+". Уточни их перед запуском.":"");
      for (const s of Object.keys(standards)){
        field(s+"-count").textContent=survey.marked?"Строк · "+n[s]:s==="rsbu"?"Формы и раскрытия":"Редакции Минфина";
        field(s).disabled=survey.marked&&!n[s];
      }
    } catch {
      if (!isCurrent(rev)) return;
      scope.textContent="Не удалось проверить стандарт. Обнови профиль и проверь доступ и названия столбцов.";
    }
    field("budget").disabled=field("tax").disabled=false;
  };
  function chooseOrg(){
    const keys=form.value==="links"?["commercial","nonprofit"]:form.value==="f0503737"?
      ["budget","autonomous"]:form.value==="vat"?["commercial","budget","autonomous"]:["commercial"];
    const previous=org.value;
    options(org,Object.fromEntries(keys.map(k=>[k,orgs[k]])),"Выбери тип");
    if (keys.includes(previous)) org.value=previous;
  }
  function requiresCard(){return ["links","reporting"].includes(form.value);}
  async function populate(){
    invalidate();clearChoices();
    const rev=revision;
    field("hint").textContent=hints[form.value]||(form.value?
      "Полная форма за 2025 или 2026 год. Нужны entity_id, date и коды строк в rXXXX или code и amount. Расходы и выплаты укажи со знаком минус.":"");
    const needs=requiresCard();
    field("link-label").hidden=!needs;
    if (!form.value||!day.value||!org.value||!sections[section]?.includes(form.value)) return;
    if (!needs) {preview.disabled=false;return;}
    const report=form.value==="reporting";
    const path=report?"rules/reporting":"rules/statement-links";
    try {
      const rows=catalog.get(path)||await api(path);
      if (!isCurrent(rev)) return;
      catalog.set(path,rows);
      choices=report?rows.filter(c=>c.standard===section&&c.organization===org.value&&c.days.includes(day.value)):
        statementOptions(rows,org.value,day.value);
      if (!choices.length) {
        note.textContent=report?"Для выбранного стандарта и периода нет сверок. Возьми 31 декабря 2025 или 2026 года.":
          "Для выбранной формы и периода нет сверок. Проверь тип организации и дату годового отчёта.";
        return;
      }
      options(link,Object.fromEntries(choices.map(c=>[c.key,c.title+(report?" · "+c.document:"")])),"Выбери сверку");
    } catch {if (isCurrent(rev)) note.textContent="Не удалось загрузить список сверок.";}
  }
  for (const name of Object.keys(sections)){
    field(name).onclick=()=>{
      if (!isCurrent(revision)||field(name).disabled) return;
      section=name;
      for (const id of Object.keys(sections)) field(id).setAttribute("aria-pressed",String(name===id));
      field("controls").hidden=false;
      options(form,Object.fromEntries(sections[name].map(k=>[k,forms[k]])),"Выбери форму");
      chooseOrg();
      field("interval").value="3600";
      return populate();
    };
  }
  form.oninput=()=>{chooseOrg();return populate();};
  day.oninput=org.oninput=populate;
  link.oninput=()=>{
    invalidate();
    card=choices.find(c=>c.key===link.value);
    preview.disabled=!card;
    field("link-card").hidden=!card;
    field("columns").replaceChildren();
    field("dictionary").open=false;
    clearLink("order");
    if (!card) return;
    const report=form.value==="reporting";
    field("caption").textContent=report?card.document+" · "+card.clause:"Сопоставляемые строки";
    field("link-code").textContent=card.formula;
    field("description").textContent=report?card.description:"";
    field("scenario").textContent=report?card.scenario:"";
    field("link-explain").textContent=card.review;
    field("dictionary").hidden=!report;
    if (report){
      showLink("order",card.order_url,card.order);
      for (const [code,label] of Object.entries(card.columns)){
        const block=view.createElement("div"),title=view.createElement("dt"),value=view.createElement("dd");
        title.textContent=(code===card.target?"Итог · ":"")+label;
        value.textContent=code+" · "+card.example[code];
        block.append(title,value);field("columns").append(block);
      }
    }
  };
  async function sample(mixed){
    const rev=revision;
    if (!isCurrent(rev)||!mixed&&!card) return;
    try {
      const csv=!mixed&&form.value==="links"?statementCSV(card,day.value):
        (await api("rules/reporting-example",{link:mixed?"mixed":card.key,day:mixed?"2025-12-31":day.value})).csv;
      if (isCurrent(rev)) download(view,csv,mixed?"dataguard-mixed-2025.csv":"dataguard-statements.csv");
    } catch {if (isCurrent(rev)) note.textContent="Не удалось подготовить пример.";}
  }
  field("example").onclick=()=>sample(false);
  field("mixed").onclick=()=>sample(true);
  preview.onclick=()=>perform(async()=>{
    if (preview.disabled||!isCurrent(revision)||!day.value||!org.value||!sections[section]?.includes(form.value)) return;
    if (requiresCard()&&(!card||card.key!==link.value)) return;
    invalidate();
    const rev=revision;
    const standard=standards[section]?section:null;
    const body={...active,form:form.value,day:day.value,organization:org.value};
    if (standard) body.standard=standard;
    if (requiresCard()) body.link=card.key;
    try {
      const draft=await api("rules/finance",body);
      if (!isCurrent(rev)) return;
      showLink("reference",draft.reference,draft.summary);
      field("coverage").textContent=draft.result.detail;
      field("findings").replaceChildren(...draft.result.checks.map(item=>{
        const row=view.createElement("div"),title=view.createElement("b"),state=view.createElement("span");
        title.textContent=item.formula;
        state.textContent="Совпало "+item.passed+(requiresCard()?" · Возможное округление "+item.rounding+
          " · Других расхождений "+item.differences:" · Расхождений "+item.failed)+" · Не сопоставлено "+item.unknown;
        row.dataset.attention=String(Boolean(item.failed||item.unknown));
        row.append(title,state);
        return row;
      }));
      field("boundary").textContent=(draft.scope||"")+" · "+(draft.token?
        "Включится только показанная проверка на выбранную дату. Остальные настройки останутся прежними.":
        "Данных недостаточно для подтверждения. Проверь состав отчёта, стандарт и дату.");
      field("result").hidden=false;
      plan=draft.token;
      confirm.disabled=!plan;
    } catch (e){ if (isCurrent(rev)) note.textContent=e.message; }
  },"Сверяю отчётные строки…");
  confirm.onclick=()=>perform(async()=>{
    if (!plan||confirm.disabled||!field("interval").reportValidity()||!isCurrent(revision)) return;
    const rev=revision;
    const seconds=Number(field("interval").value);
    const label=(standards[section]||forms[form.value])+" · "+day.value;
    confirm.disabled=true;
    try {
      await api("rules/confirm",{token:plan,interval_seconds:seconds,confirmed:true,boundary_ok:true});
      if (isCurrent(rev)){
        plan=null;
        note.textContent=label+" · мониторинг включён. Интервал "+seconds+" с. Настройки в разделе «Мои правила».";
      }
      await refresh();
    } catch (e) {
      if (isCurrent(rev)) {plan=null;note.textContent=e.message+" Обнови список правил перед повторным запуском.";}
    }
  },"Сохраняю расписание…");
  reset();
  return {reset};
}
