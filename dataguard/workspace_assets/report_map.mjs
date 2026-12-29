// Report inputs, public explanations and owner-only cells have separate rendering paths.
import { publicLink } from "./finance.mjs";

export const safeLink=publicLink;

export function sheetOptions(profiles,project) {
  return profiles.filter(p=>p.engine==="duckdb"&&(p.project||"Личное")===project)
    .flatMap(p=>(p.sheets||[]).map(sheet=>({id:p.id,table:sheet.table,label:p.label,
      headers:sheet.headers||[],rows:sheet.rows})));
}

export function formulaText(model) {
  return model.expression.replace(/\b[ABC]\b/g,l=>model.inputs["ABC".indexOf(l)]);
}

const labels={
  offset:"Взаимная компенсация",chain:"Цепочка расчёта",composition:"Состав показателя",
  cash_bridge:"Оценка движения денег",movement:"Изменение остатка",discovered:"Гипотеза по данным",
};
const units={rubles:"руб.",units:"ед.",thousands:"тыс.",millions:"млн"};
const total=n=>Number(n||0).toLocaleString("ru-RU");
const fieldsText=list=>list?.length?list.join(" · "):"—";
const rawNumber=value=>value===undefined||value===null?"—":String(value).replace(".",",");

function renderer(view,ui) {
  function tag(type,content,style) {
    const n=view.createElement(type);
    if (content!==undefined) n.textContent=String(content);
    if (style) n.className=style;
    return n;
  }
  function fold(title,open=false) {
    const box=tag("details");
    box.open=open;
    box.append(tag("summary",title));
    return box;
  }
  function pair(label,value) {
    const p=tag("div",undefined,"map-pair");
    p.append(tag("span",label),tag("strong",value));
    return p;
  }
  function info(data,references) {
    const c=data.coverage,stats=tag("div",undefined,"map-stats"),summary=ui("summary");
    for (const [label,value] of [["Объектов",c.groups],["Связано из разных листов",c.joined],
      ["Показателей",c.metrics],["Конфликтов значений",c.conflicts]]) stats.append(pair(label,total(value)));
    const legend=fold("Источники и пропуски");
    legend.append(tag("p","Время среза "+data.as_of+". Стандарт выбирается отдельно для каждого разбора."));
    data.sources.forEach((s,i)=>{
      const source=references[i];
      legend.append(pair("Лист "+s.index+" · "+source.label+" / "+source.table,
        "Строк "+total(s.rows)+" · прошлый год "+total(s.prior)));
      if (!s.marked) legend.append(tag("small","В листе нет признака стандарта. Применён выбранный вручную."));
      const exclusions=[["другой стандарт",s.other_standard],["неясный стандарт",s.unknown_standard],
        ["другая дата",s.other_date],["вне периода действия",s.other_window],["ошибка привязки",s.invalid]]
        .filter(([,n])=>n).map(([label,n])=>label+" — "+total(n));
      if (exclusions.length) legend.append(tag("p","Пропущено · "+exclusions.join(" · ")));
    });
    if (c.duplicates) legend.append(tag("p","Повторы показателей — "+total(c.duplicates)+
      ". Даже совпадающие суммы исключены из вычислений по этим полям."));
    const d=data.discovery||{};
    legend.append(tag("p","Поиск формул · полей "+total(d.screened)+" · организаций в подборе "+total(d.train)+
      " · в независимой проверке "+total(d.validation)+" · проверено гипотез "+total(d.tested)+"."));
    if (d.limited||d.excluded) legend.append(tag("small","Поиск ограничен выборкой сопоставимых организаций и полей."));
    summary.replaceChildren(stats,legend);
    const findings=ui("insights");
    findings.replaceChildren();
    if (!data.insights.length) findings.append(tag("p",c.groups?
      "Сложных связей с достаточными данными не найдено. Ниже доступны показатели и их привязки.":
      "Нет данных для этого среза. Проверьте дату, стандарт и имена полей."));
    for (const [i,entry] of data.insights.entries()) {
      const card=fold(entry.title+" · "+entry.target, i<2);
      card.className="map-insight "+entry.kind;
      card.append(tag("small",labels[entry.kind]+" · наблюдений "+total(entry.observations)+
        " · листы "+fieldsText(entry.sources)));
      if (entry.levels) {
        card.append(tag("p","Уровней расчёта — "+entry.levels+". Исходные поля — "+fieldsText(entry.leaves)+"."));
        if (entry.components?.length) card.append(tag("p","Расхождения в промежуточных итогах · "+fieldsText(entry.components)));
      }
      if (entry.kind==="composition") {
        card.append(tag("p","Возможный состав дополнительных строк"));
        for (const line of entry.alternatives||[]) card.append(tag("code",line.length?line.join(" + "):"Без добавления строк"));
        if (entry.ambiguous) card.append(tag("p","Единая трактовка для всех наблюдений пока не установлена."));
      }
      if (entry.kind==="discovered") {
        if (entry.ambiguous) card.append(tag("p","Возможны разные формулы. Совпадения не выбирают между ними."));
        for (const model of entry.models) {
          card.append(tag("code",entry.target+" = "+formulaText(model)),
            tag("p","На других организациях совпало "+model.matched+" из "+model.validation+
              ". При перемешивании — "+(model.control_fraction*100).toLocaleString("ru-RU")+"%."));
        }
        card.append(tag("p","Исключений по первому варианту — "+entry.exceptions+"."));
      }
      card.append(tag("p",entry.review,"map-guidance"));
      findings.append(card);
    }
  }
  function metrics(data,query,limit) {
    const target=ui("metrics"),filter=query.trim().toLocaleLowerCase("ru-RU");
    const checks=new Map(data.checks.map(x=>[x.key,x]));
    const lines=data.metrics.filter(m=>[m.key,m.label].some(s=>s.toLocaleLowerCase("ru-RU").includes(filter)));
    target.replaceChildren();
    for (const m of lines.slice(0,limit)) {
      const box=fold(m.key+" · "+m.label);
      box.append(tag("p","Листы "+fieldsText(m.sources)+" · чисел "+total(m.numeric)+" · пустых "+
        total(m.empty)+" · других значений "+total(m.other)+" · повторов "+total(m.duplicates)));
      for (const [name,ids] of [["Считается из",m.calculated_by],["Участвует в",m.used_by],["Сверяется с",m.related]]) {
        for (const id of ids||[]) {
          const check=checks.get(id);
          if (!check) continue;
          const linked=check.target===m.key?check.inputs:[check.target];
          box.append(pair(name+" · "+check.title,fieldsText(linked)));
          box.append(tag("p","Совпало "+total(check.within)+" · расхождений "+total(check.different)+
            " · возможных округлений "+total(check.rounding)+" · неполных "+total(check.missing)+
            " · на сверку "+total(check.review)));
          if (check.absent?.length) box.append(tag("small","Не хватает полей · "+fieldsText(check.absent)));
          const url=safeLink(check.source);
          if (url) {
            const link=tag("a","Основание проверки ↗");
            link.href=url;
            link.target="_blank";
            link.rel="noopener noreferrer";
            box.append(link);
          }
        }
      }
      for (const entry of data.insights.filter(x=>x.kind==="discovered")) {
        for (const model of entry.models) {
          if (entry.target===m.key||model.inputs.includes(m.key)) box.append(tag("code","Гипотеза · "+entry.target+" = "+formulaText(model)));
        }
      }
      target.append(box);
    }
    if (!lines.length) target.append(tag("p","Совпадений нет."));
    ui("more").hidden=lines.length<=limit;
  }
  function privateRow(data) {
    const element=ui("row"),record=data.rows[0];
    element.replaceChildren();
    if (!record) return;
    const d=record.dimensions;
    element.append(tag("h3",[d.entity_id||"Объект без идентификатора",d.item_id,d.department_id,d.version,
      units[d.unit]||d.unit,d.currency].filter(Boolean).join(" · ")));
    if (record.blocked) element.append(tag("p","Контекст строки неоднозначен. Выводы по ней требуют сверки."));
    if (record.duplicates.length) element.append(tag("p","Не выбрана сумма для повторов · "+fieldsText(record.duplicates)));
    for (const entry of data.insights) {
      const proof=record.evidence[entry.id];
      if (!proof) continue;
      const card=fold(entry.title+" · "+entry.target,entry.kind==="offset"||entry.kind==="discovered");
      if (entry.kind==="discovered") {
        card.append(tag("small",proof.cohort==="holdout"?"Независимая выборка":"Выборка подбора формулы"));
        for (const alt of proof.alternatives) {
          const model=entry.models[alt.index];
          card.append(tag("code",formulaText(model)));
          for (const k of model.inputs) card.append(pair(k,rawNumber(record.values[k])));
          card.append(pair("Указано",rawNumber(alt.reported)),pair("По гипотезе",rawNumber(alt.calculated)),
            pair(alt.matches?"В пределах точности":"Исключение из формулы",rawNumber(alt.residual)));
        }
      } else if (entry.kind==="composition") {
        card.append(pair("Остаток",rawNumber(proof.residual)),pair("Вариантов",proof.possibilities));
        for (const line of proof.alternatives) card.append(tag("code",line.length?line.join(" + "):"Без добавления строк"));
      } else {
        card.append(pair("В отчёте",rawNumber(proof.reported)),pair("По исходным показателям",rawNumber(proof.from_inputs)));
        for (const [k,v] of Object.entries(proof.components||{})) card.append(pair(k,rawNumber(v)));
        if (proof.cancelled!==undefined) card.append(pair("Взаимно погасилось",rawNumber(proof.cancelled)));
        card.append(pair("Остаток разницы",rawNumber(proof.unexplained)));
      }
      element.append(card);
    }
    for (const [label,vals] of [[data.day,record],[record.prior?.day,record.prior]]) {
      if (!vals) continue;
      const all=fold("Все переданные значения · "+label);
      for (const [key,value] of Object.entries(vals.values))
        all.append(pair(key+" · "+(vals.origins[key]?"лист "+vals.origins[key]:"повтор"),value??"—"));
      element.append(all);
    }
  }
  return {tag,info,metrics,privateRow};
}

export function setupReportMap({view,api,imported}) {
  const ui=id=>view.getElementById("map-"+id);
  const {tag,info,metrics,privateRow}=renderer(view,ui);
  const project=ui("project"),day=ui("day"),note=ui("note");
  let profiles=[],available=[],marked=[],aliases=[],choices=[],query=null,summary=null;
  let revision=0,page=0,session=0,request,visible=0,loading=false;
  function option(value,title) {
    const item=tag("option",title);
    item.value=value;
    return item;
  }
  function hide() {
    page++;
    ui("row").replaceChildren();
    ui("position").textContent="";
    ui("show").hidden=ui("show").disabled=false;
    ui("prev").hidden=ui("next").hidden=ui("hide").hidden=true;
  }
  function reset() {
    revision++;
    request?.abort();
    request=new AbortController();
    hide();
    query=summary=null;
    visible=60;
    note.textContent="";
    ui("catalog").hidden=ui("pagination").hidden=true;
    for (const id of ["summary","insights","metrics"]) ui(id).replaceChildren();
    ui("find").value="";
    ui("run").disabled=false;
    return revision;
  }
  function bindings() {
    choices=[];
    if (ui("options").open) {
      for (const i of marked) {
        for (const field of available[i].headers) {
          if (!aliases[i].has(field)) choices.push({i,field});
        }
      }
    }
    ui("from").replaceChildren(...choices.map(({i,field},j)=>
      option(String(j),available[i].table+" · "+field)));
    const list=ui("bindings");
    list.replaceChildren();
    for (const i of marked) {
      for (const [field,to] of aliases[i]) {
        const remove=tag("button",available[i].table+" · "+field+" → "+to+" ×","secondary");
        remove.type="button";
        remove.onclick=()=>{aliases[i].delete(field);reset();bindings();};
        list.append(remove);
      }
    }
  }
  function choose(initial=[]) {
    reset();
    marked=[];
    available=sheetOptions(profiles,project.value);
    aliases=available.map(()=>new Map());
    const container=ui("sheets");
    container.replaceChildren();
    for (const [i,s] of available.entries()) {
      const row=tag("label"),box=tag("input"),title=tag("span",s.table);
      box.type="checkbox";
      title.append(tag("small",s.label+" · "+total(s.rows)+" строк"));
      if (initial.includes(s.id)&&marked.length<8) {
        marked.push(i);
        box.checked=true;
      }
      box.onchange=()=>{
        if (box.checked&&!marked.includes(i)&&marked.length>=8) {
          box.checked=false;
          note.textContent="За один раз можно связать до восьми листов.";
          return;
        }
        reset();
        marked=marked.filter(n=>n!==i);
        if (box.checked) marked.push(i);
        else aliases[i].clear();
        marked.sort((a,b)=>a-b);
        bindings();
      };
      row.append(box,title);
      container.append(row);
    }
    ui("to").value="";
    bindings();
    if (!available.length) note.textContent="Загрузи файл в песочницу или открой пример.";
  }
  function sources(items) {
    profiles=items.filter(p=>p.engine==="duckdb");
    const names=[...new Set(profiles.map(p=>p.project||"Личное"))],old=project.value;
    project.replaceChildren(...names.map(name=>option(name,name)));
    if (names.includes(old)) project.value=old;
    choose();
  }
  function clear() {
    session++;
    loading=false;
    ui("demo").disabled=false;
    ui("standard").value=day.value=ui("moment").value="";
    ui("org").value="commercial";
    sources([]);
    note.textContent="";
  }
  function build() {
    const selected=marked.map(i=>{
      const {id,table}=available[i];
      const input={id,table};
      if (aliases[i].size) input.aliases=Object.fromEntries(aliases[i]);
      return input;
    });
    if (!selected.length||!day.value||!ui("standard").value||!ui("org").value) return null;
    const state={sources:selected,standard:ui("standard").value,organization:ui("org").value,day:day.value};
    if (ui("moment").value) {
      const moment=new Date(ui("moment").value);
      if (!Number.isFinite(moment.getTime())) return null;
      state.as_of=moment.toISOString();
    }
    return state;
  }
  async function run() {
    const params=build();
    const id=reset();
    if (!params) {
      note.textContent="Выбери листы, дату отчёта, вид организации и стандарт.";
      return;
    }
    ui("run").disabled=true;
    note.textContent="Собираю показатели и проверяю возможные связи…";
    try {
      const data=await api("rules/finance-map",params,request.signal);
      if (id!==revision) return;
      summary=data;
      query=params;
      info(data,marked.map(i=>available[i]));
      note.textContent="Сводка без сумм. Поиск связей не создаёт правил или инцидентов.";
      ui("pagination").hidden=!data.coverage.groups;
      ui("catalog").hidden=!data.metrics.length;
      metrics(data,"",visible);
    } catch (e) {
      if (id!==revision) return;
      reset();
      note.textContent=e.status===409?"Один из листов занят или изменился. Повтори сборку.":
        "Не удалось собрать карту. Проверь доступ, форматы дат, лимиты и привязки полей.";
    } finally {
      if (id===revision) ui("run").disabled=false;
    }
  }
  async function reveal(offset) {
    if (!query||!summary||offset<0||offset>=summary.coverage.groups) return;
    const ticket=++page,stamp=summary.snapshot;
    ui("row").replaceChildren();
    ui("show").disabled=ui("next").disabled=ui("prev").disabled=true;
    ui("position").textContent="Загружаю объект…";
    ui("hide").hidden=false;
    try {
      const data=await api("rules/finance-map",{...query,as_of:summary.as_of,snapshot:stamp,
        include_rows:true,limit:1,offset},request.signal);
      if (ticket!==page) return;
      if (data.snapshot!==stamp||data.rows.length!==1) throw Error();
      privateRow(data);
      ui("show").hidden=true;
      ui("prev").hidden=offset===0;
      ui("next").hidden=data.next_offset===null;
      ui("prev").disabled=ui("next").disabled=false;
      ui("prev").onclick=()=>reveal(offset-1);
      const next=data.next_offset;
      ui("next").onclick=()=>next!==null&&reveal(next);
      ui("position").textContent="Объект "+total(offset+1)+" из "+total(summary.coverage.groups);
    } catch {
      if (ticket!==page) return;
      reset();
      note.textContent="Не удалось подтвердить срез. Собери карту заново.";
    }
  }
  ui("options").ontoggle=async()=>{
    if (!ui("options").open) return;
    bindings();
    if (ui("fields").children.length) return;
    try {
      const {fields}=await api("rules/finance-map-fields");
      ui("fields").replaceChildren(...Object.entries(fields).map(([field,label])=>option(field,label)));
    } catch { /* Explicit codes are usable without field suggestions. */ }
  };
  ui("add").onclick=()=>{
    const choice=choices[Number(ui("from").value)],value=ui("to").value.trim();
    if (!choice||!value||value.length>64) return;
    reset();
    aliases[choice.i].set(choice.field,value);
    ui("to").value="";
    bindings();
  };
  ui("demo").onclick=async()=>{
    if (loading) return;
    loading=ui("demo").disabled=true;
    const account=session,id=reset();
    note.textContent="Создаю учебную книгу…";
    try {
      const data=await api("rules/finance-map-example",undefined,request.signal);
      if (id!==revision||!data.synthetic||!data.xlsx||data.xlsx.length>1000000) return;
      const bytes=Uint8Array.from(atob(data.xlsx),c=>c.charCodeAt(0));
      const file=new File([bytes],"dataguard-map.xlsx",{type:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"});
      const profile=await api("excel",file,request.signal);
      if (id!==revision) return;
      await imported(profile.id);
      if (account!==session||!profiles.some(p=>p.id===profile.id)) return;
      project.value=profile.project||"Личное";
      choose([profile.id]);
      ui("standard").value="rsbu";
      ui("org").value="commercial";
      day.value=data.day;
      ui("moment").value="";
      await run();
    } catch {
      if (id===revision) note.textContent="Не удалось создать пример. Проверь доступ к песочнице.";
    } finally {
      if (account===session) loading=ui("demo").disabled=false;
    }
  };
  ui("run").onclick=run;
  ui("show").onclick=()=>reveal(0);
  ui("hide").onclick=hide;
  ui("find").oninput=()=>{visible=60;if (summary) metrics(summary,ui("find").value,visible);};
  ui("more").onclick=()=>{visible+=60;if (summary) metrics(summary,ui("find").value,visible);};
  project.onchange=()=>choose();
  ui("org").onchange=ui("standard").onchange=day.oninput=ui("moment").oninput=reset;
  clear();
  return {sources,clear};
}
