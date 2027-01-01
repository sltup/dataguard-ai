import { sourceURL } from "./discovery.mjs";
// The only locally generated files are server-provided synthetic examples.
// Real ledgers stay in the authenticated sandbox and are never copied to the demo endpoint.
const roles = {
  margin: ["contracts", "sales_events", "logistics_pool", "margin_report"],
  treasury: ["tranches", "rates", "treasury_events", "interest_report"],
  credit: ["facilities", "scenario_weights", "risk_curves", "loss_report"],
  ov1: ["risk_market", "risk_methods", "risk_other", "ov1_report"],
};
const versions = ["fault", "normal", "partial"];
const units = { RUB: "₽", EUR: "€" };
const ov1Source="https://www.eba.europa.eu/assets/TE2025/Full_database/883401/2025_EU-wide_Transparency_exercise_Mapped_templates.xlsx";
const labels = {
  net_sales: "Выручка за вычетом возвратов", goods_cost: "Себестоимость", rebate: "Ретробонус",
  logistics: "Расчётная логистика", interest_close: "Проценты к уплате", principal_close: "Основной долг",
  paid: "Уплачено процентов", gross_exposure: "Долг", present_recoveries: "Ожидаемые возвраты с дисконтом",
  without_survival: "Альтернатива без учёта выживания", stage: "Стадия риска", target: "Итог",
  market_rwa: "Рыночный риск", standardised_rwa: "Из него по стандартному подходу",
  ima_rwa: "Из него по внутренним моделям", other_rwa: "Прочие риски", combined: "Общий итог двух статей",
  r0520: "0520 · база рыночного риска", r0530: "0530 · стандартный подход",
  r0580: "0580 · внутренние модели", r0630: "0630 · первая часть прочих рисков",
  r0690: "0690 · вторая часть прочих рисков", r0755: "0755 · перенос с учётом во внутренних моделях",
  r0770: "0770 · перенос только в рыночный риск",
};
const measures = {margin:"Маржа",treasury:"Начислено процентов",credit:"Резерв",ov1:"Рыночный риск"};
const mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";

export function showStoredMethod(parent,method,add) {
  const details=add(parent,"details","","stored-method");
  add(details,"summary","Как считали · "+method.summary);
  if (method.formulas) {
    const formulas=add(details,"dl");
    for (const [name,value] of Object.entries(method.formulas)) {
      const field=add(formulas,"div");
      add(field,"dt",labels[name]||name);
      add(field,"dd",value);
    }
  }
  if (method.limits?.length) {
    const list=add(details,"ul");
    for (const rule of method.limits) add(list,"li",rule);
  }
  if (method.source) {
    const ref=add(details,"div","","edition-links");
    const trusted=method.source.url===ov1Source ? ov1Source :
      (method.authority ? sourceURL({url:method.source.url}) : null);
    const source=add(ref,trusted?"a":"span",method.source.locator);
    if (trusted) {
      source.href=trusted;
      source.target="_blank";
      source.rel="noopener noreferrer";
    }
    if (method.source.digest) add(ref,"small","SHA-256 · "+method.source.digest);
  }
}

export function formatMoney(value,currency) {
  const match=/^(-?)([0-9]+)(?:\.([0-9]+))?$/.exec(String(value));
  if (!match) return "—";
  const [,minus,whole,frac=""]=match;
  return (minus?"−":"")+whole.replace(/\B(?=(\d{3})+(?!\d))/g,"\u202f")+","+frac.padEnd(2,"0")+
    " "+(units[currency]||currency);
}

function save(file) {
  const url=URL.createObjectURL(file);
  const a=document.createElement("a");
  a.href=url;
  a.download=file.name;
  a.click();
  setTimeout(()=>URL.revokeObjectURL(url),2000);
}

function renderer(view) {
  function tag(name,value,style) {
    const item=view.createElement(name);
    if (value!==undefined) item.textContent=String(value);
    if (style) item.className=style;
    return item;
  }
  function fold(title,open=false) {
    const node=tag("details");
    node.append(tag("summary",title));
    node.open=open;
    return node;
  }
  function grid(labels,values,source=false,highlightDifference=false) {
    const scroll=tag("div",undefined,source?"table-wrap":"table-wrap calc-compact");
    const table=tag("table"),head=tag("thead"),tr=tag("tr"),body=tag("tbody");
    for (const label of labels) {
      const field=tag("th",label);
      field.scope="col";
      tr.append(field);
    }
    head.append(tr);
    for (const row of values) {
      const tr=tag("tr");
      for (const [i,cell] of row.entries()) {
        const td=tag("td",cell==null||cell===""?"—":cell);
        td.setAttribute("data-column",labels[i]);
        if (highlightDifference && i===3 && /^[+−]/.test(cell)) td.className="calc-delta";
        tr.append(td);
      }
      body.append(tr);
    }
    table.append(head,body);
    scroll.append(table);
    return scroll;
  }
  function items(lines,ordered=false) {
    const list=tag(ordered?"ol":"ul");
    for (const line of lines) list.append(tag("li",line));
    return list;
  }
  function metric(label,value) {
    const box=tag("div");
    box.append(tag("small",label),tag("strong",value));
    return box;
  }
  function entry(row,policy,caseId,open) {
    const money=n=>formatMoney(n,row.currency);
    const title=[row.object,row.entity,row.version,row.different?"Отклонение":"Совпало"].join(" · ");
    const card=fold(title,open);
    if (caseId==="ov1" && row.bridge) {
      const amounts=grid(["Статья","В отчёте","Пересчитано","Разница"],row.bridge.map(line=>[
        labels[line.field],money(line.reported),money(line.expected),
        (line.gap!=="0.00"&&!line.gap.startsWith("-")?"+":"")+money(line.gap)]),false,true);
      amounts.className+=" ov1-breakdown";
      card.append(amounts,tag("small","Разница — сумма в отчёте за вычетом расчётной. Две строки «Из него» уже входят в рыночный риск."));
    } else {
      const values=tag("div",undefined,"calc-values");
      values.append(metric(measures[caseId]+" в отчёте",money(row.reported)),
                    metric("Пересчитано",money(row.expected)),metric("Отчёт минус расчёт",money(row.gap)));
      card.append(values);
    }
    if (!row.visible) card.append(tag("p","Не сходится движение или контрольный итог. Проверьте первичные регистры.","calc-warning"));
    if (!row.bridge && row.deviations?.some(k=>k!=="target")) {
      card.append(tag("p","Связанные расхождения в полях «"+row.deviations.filter(k=>k!=="target")
        .map(k=>labels[k]||k).join("», «")+"»."));
    }
    if (row.drivers) {
      const d=row.drivers;
      card.append(grid(["Отгружено, кг","После возврата, кг","Весь пул","Отнесено на договор","По массе нетто"],
        [[d.gross_kg,d.net_kg,money(d.pool),money(d.allocated),money(row.components.logistics)]]));
      if (row.causes.includes("gross_weight")&&d.before_returns) {
        card.append(tag("p","До возврата доля договора была "+d.gross_kg+" из "+d.pool_gross_kg+
          " кг. Это даёт "+money(d.before_returns)+". После возврата доля составила "+d.net_kg+" из "+
          d.pool_net_kg+" кг, расходы по договору — "+money(row.components.logistics)+"."));
      }
    }
    if (row.segments) {
      card.append(tag("p","База "+row.basis+" дней. Дата окончания в интервал не входит."),
        grid(["С","До","Дней","Остаток","Ставка годовых","Начисление"],
          row.segments.map(s=>[s.start,s.until,s.days,money(s.principal),percent(s.rate),money(s.interest)])),
        tag("small","На экране интервалы округлены. Итог считается по точным значениям."));
    }
    if (row.scenarios) {
      const drivers={dpd:"просрочка от 30 дней",default:"признак дефолта",
        watchlist:"договор на наблюдении",pd:"исходная вероятность дефолта выросла как минимум вдвое"};
      card.append(tag("p","Стадия риска "+row.previous_stage+" → "+row.stage+". В отчёте указана стадия "+row.reported_stage+"."),
        tag("p",row.stage_drivers?.length?"Основание — "+row.stage_drivers.map(k=>drivers[k]).join(", ")+".":"Нет признаков повышения стадии."),
        grid(["Сценарий","Вес",row.stage===3?"Возвраты с дисконтом":"Потери с дисконтом","С учётом веса"],
          row.scenarios.map(s=>[s.scenario,percent(s.weight),money(s.discounted),money(s.contribution)])));
      if (row.causes.includes("prior_horizon")) {
        card.append(tag("p","Часть потерь за пределами первого года до взвешивания"),
          grid(["Сценарий","Вес","Годы со второго по последний"],
            row.scenarios.map(s=>[s.scenario,percent(s.weight),money(s.outside_first_year)])));
      }
    }
    if (row.different) {
      const info=tag("div",undefined,"calc-warning");
      info.append(tag("strong",row.ambiguous?"Несколько объяснений дают ту же сумму":
        row.causes.length?"Возможное объяснение":"Однозначная причина не установлена"));
      if (row.causes.length) info.append(items(row.causes.map(key=>policy.causes[key])));
      if (row.causes.includes("posting_date")&&row.posting_effect?.length) {
        info.append(tag("p","Что изменится при начислении с даты проводки"),
          grid(["С","До","Дней","Разница в долге","Разница в процентах"],row.posting_effect.map(s=>
            [s.start,s.until,s.days,money(s.principal_delta),money(s.interest_delta)])));
      }
      info.append(tag("p",row.review));
      card.append(info);
    }
    const parts=fold("Ход расчёта и показатели");
    parts.append(items(row.steps,true));
    const metrics=Object.entries(row.components).map(([k,v])=>[
      labels[k]||(k.startsWith("year_")?"Год "+k.slice(5)+(row.stage===1&&k!=="year_1"?" · вне горизонта":""):k),money(v)]);
    parts.append(grid(["Показатель","Значение"],metrics));
    const variants=Object.entries(row.alternative_totals||{});
    if (variants.length) parts.append(grid(["Другая методика",row.bridge?"Рыночный риск":"Какой итог получится"],
      variants.map(([k,v])=>[policy.causes[k],money(v)])));
    card.append(parts);
    return card;
  }
  function compare(replacement,policy) {
    const {method:old,edition,incidents,paused}=replacement;
    const card=fold("Что изменится после подтверждения",true);
    card.append(tag("p","Предыдущая редакция №"+edition+(old?.revision?" · "+old.revision:"")),
      tag("p",old?.summary||"Прежняя формула не сохранена. Проверьте условия и подтвердите расчёт заново."),
      tag("p","Новая редакция · "+(policy.revision?policy.revision+" · ":"")+policy.summary));
    const before=old?.formulas||{},after=policy.mappings?.find(m=>m.selected)?.formulas||{};
    const rows=[...new Set([...Object.keys(before),...Object.keys(after)])]
      .map(k=>[labels[k]||k,before[k]||"—",after[k]||"—"]);
    if (rows.length) card.append(grid(["Показатель","Было","Станет"],rows));
    if (old?.source||policy.source) {
      const digest=x=>x?.source?.digest?.slice(0,12)||"нет";
      card.append(tag("p","Версии источника по SHA-256 · "+digest(old)+" → "+digest(policy)));
    }
    if (old?.limits) {
      const limits=fold("Прежние условия расчёта");
      limits.append(items(old.limits));
      card.append(limits);
    }
    card.append(tag("p",incidents?"Открытых инцидентов у прежней редакции — "+incidents+
      ". Они получат отметку «Изменена редакция».":"Открытых инцидентов нет."),
      tag("p","Прежний результат останется в архиве. Данные в книге не изменятся."),
      tag("p",paused?"Мониторинг останется на паузе.":"Сразу пересчитаем этот срез. Интервал останется прежним."));
    return card;
  }
  return function render(target,data,caseId,isDemo) {
    const {policy,result:r}=data;
    const header=tag("div",undefined,"calc-conclusion "+r.status);
    const hiddenGap=caseId==="ov1" && !r.incomplete && r.status==="breach" && r.visible_totals==="match";
    const status=hiddenGap?"Сумма сходится. Проверьте состав статей":
      r.status==="breach"?"Есть расхождения":r.status==="pass"?"Расчёт подтверждён":"Данных недостаточно";
    header.append(tag("small",isDemo?"Синтетические регистры · "+data.day:data.scope),
      tag("h3",status));
    if (hiddenGap && r.total===1 && r.rows[0]?.bridge) {
      const {gap,currency}=r.rows[0];
      const [market,other]=gap.startsWith("-")?["ниже","выше"]:["выше","ниже"];
      header.append(tag("p",gap==="0.00"?"Разница только в разбивке по подходам. Обе основные статьи совпали.":
        "В отчёте рыночный риск "+market+" на "+formatMoney(gap.replace(/^-/,""),currency)+
        ", а прочие риски "+other+" на ту же сумму."));
    } else if (hiddenGap) {
      header.append(tag("p","Проверено периметров — "+r.total+". С расхождениями по строкам — "+r.differences+"."));
    } else {
      header.append(tag("p",policy.summary),tag("p",r.detail));
    }
    if (caseId==="ov1" && policy.source?.url===ov1Source) {
      const source=tag("a",policy.source.locator+" ↗","ov1-source");
      source.href=ov1Source;
      source.target="_blank";
      source.rel="noopener noreferrer";
      header.append(tag("small",isDemo?policy.revision+" · ":"Источник · "),source);
    }
    target.replaceChildren(header);
    if (!isDemo&&data.replacement) target.append(compare(data.replacement,policy));
    if (caseId==="ov1" && policy.mappings?.length) {
      const versions=fold("Как изменился расчёт");
      const names=policy.mappings.map(m=>m.form+(m.selected?" · выбрано":""));
      for (const m of policy.mappings) {
        versions.append(tag("p",m.form+" · "+m.dates.map(day=>day.split("-").reverse().join(".")).join(" и ")));
      }
      versions.append(grid(["Статья",...names],Object.keys(policy.mappings[0].formulas).map(k=>
        [labels[k],...policy.mappings.map(m=>m.formulas[k])])));
      versions.append(tag("p","Числа с ведущими нулями обозначают коды строк. По другим датам этого выпуска данных нет."));
      target.append(versions);
    }
    if (r.truncated) target.append(tag("p","Показаны первые 50 объектов, начиная с расхождений. Итог учитывает всю выборку."));
    for (const [i,row] of r.rows.entries()) target.append(entry(row,policy,caseId,i===0));
    const method=fold("Как устроена эта методика");
    method.append(tag("p","Это учебные условия внутреннего расчёта. По ним нельзя судить о соответствии требованиям регулятора."),
      items(policy.limits),grid(["Лист","Роль в расчёте"],Object.entries(policy.registers)));
    target.append(method);
    if (isDemo) {
      const inputs=fold("Посмотреть исходные регистры · "+data.sources.length);
      for (const s of data.sources) {
        inputs.append(tag("h4",policy.registers[s.table]+" · "+s.table),
          grid(s.columns,s.rows.map(row=>s.columns.map(k=>row[k])),true));
      }
      target.append(inputs);
    }
  };
}

function percent(v) {
  return (Number(v)*100).toLocaleString("ru-RU",{maximumFractionDigits:10})+"%";
}

export function setupInternalReports({view,api,refresh,imported,selectBook,download=save}) {
  const ui=id=>view.getElementById("internal-"+id);
  const render=renderer(view);
  const source=ui("source"),day=ui("day"),note=ui("note"),output=ui("result");
  let books=[],key=null,version="fault",draft=null,example=null,serial=0,session=0,request;
  let intervalBeforeReview;
  function selection() {
    return books.find(p=>String(p.id)===source.value&&p.engine==="duckdb"&&key&&
      roles[key].every(name=>p.sheets?.some(s=>s.table===name)));
  }
  function reset() {
    serial++;
    request?.abort();
    request=new AbortController();
    draft=example=null;
    if (intervalBeforeReview!==undefined) ui("interval").value=intervalBeforeReview;
    intervalBeforeReview=undefined;
    ui("interval").disabled=false;
    ui("confirm").textContent="Подтвердить и включить мониторинг";
    note.textContent="";
    output.replaceChildren();
    ui("consent").hidden=ui("examples").hidden=ui("tracking").hidden=true;
    ui("tracking").onclick=null;
    ui("confirm").disabled=ui("load").disabled=ui("download").disabled=true;
    ui("preview").disabled=!selection();
    return serial;
  }
  function clear() {
    books=[];
    key=null;
    session++;
    reset();
    ui("body").hidden=true;
    day.value="";
    ui("interval").value="3600";
    source.replaceChildren();
    for (const id of Object.keys(roles)) ui(id).setAttribute("aria-pressed","false");
  }
  function option(value,label) {
    const item=view.createElement("option");
    item.value=value;
    item.textContent=label;
    return item;
  }
  function choices(preferred) {
    const valid=books.filter(p=>p.engine==="duckdb"&&roles[key].every(name=>p.sheets?.some(s=>s.table===name)));
    source.replaceChildren(option("","Учебный пример"),...valid.map(p=>option(String(p.id),
      [p.project,p.label].filter(Boolean).join(" · "))));
    source.value=valid.some(p=>p.id===preferred)?String(preferred):"";
    ui("fields").hidden=!source.value;
    ui("versions").hidden=Boolean(source.value);
    ui("preview").disabled=!source.value;
  }
  function sources(profiles,preferred) {
    books=profiles;
    if (!key) return;
    // The initial connection list can arrive after a user has started a demo.
    // Only a private preview or a selected replacement depends on that list.
    if (!source.value&&!preferred) {
      choices(null);
      return;
    }
    const prev=preferred??Number(source.value);
    reset();
    choices(prev);
    if (source.value) note.textContent="Выберите конец месяца и пересчитайте показатели этой книги.";
    else note.textContent="Выберите версию примера или загрузите книгу с теми же четырьмя листами.";
  }
  function error(id) {
    if (serial!==id) return;
    note.textContent="Проверка не завершена. Проверьте доступ, дату и состав листов. Повторите предпросмотр.";
    ui("preview").disabled=!selection();
  }
  async function demo(ver) {
    version=ver;
    choices(null);
    const id=reset();
    ui("body").hidden=false;
    for (const v of versions) ui(v).setAttribute("aria-pressed",String(v===version));
    note.textContent="Собираю четыре регистра…";
    try {
      const data=await api("rules/internal-demo",{case:key,version},request.signal);
      if (id!==serial||!data.synthetic||data.case!==key||data.version!==version) return;
      render(output,data,key,true);
      example=data;
      day.value=data.day;
      note.textContent="Все данные вымышлены. Можно скачать текущую версию или создать отдельную книгу в песочнице.";
      ui("examples").hidden=ui("load").disabled=ui("download").disabled=false;
    } catch {error(id);}
  }
  async function preview() {
    const profile=selection();
    if (!profile||!day.value||ui("preview").disabled) return;
    const id=reset();
    const params={id:profile.id,case:key,table:roles[key].at(-1),day:day.value};
    ui("preview").disabled=true;
    note.textContent="Пересчитываю показатели по регистрам…";
    try {
      const data=await api("rules/internal",params,request.signal);
      if (id!==serial||selection()!==profile||params.day!==day.value) return;
      render(output,data,key,false);
      ui("preview").disabled=false;
      if (data.token&&!data.result.incomplete&&["pass","breach"].includes(data.result.status)) {
        const {replacement}=data;
        draft={token:data.token,profile,day:params.day,replacement};
        ui("consent").hidden=ui("confirm").disabled=false;
        note.textContent="Сверьте методику и результаты перед включением мониторинга.";
        if (replacement) {
          intervalBeforeReview=ui("interval").value;
          ui("interval").value=String(replacement.interval);
          ui("interval").disabled=true;
          ui("confirm").textContent=replacement.paused?"Утвердить и оставить на паузе":"Утвердить замену и пересчитать";
          note.textContent="Сверьте редакции методики за "+params.day+". Замена затронет только этот срез.";
        }
      } else {
        note.textContent="Часть данных недоступна. Уточните исходные регистры и повторите расчёт.";
      }
    } catch {error(id);}
  }
  function file() {
    const bytes=Uint8Array.from(atob(example.xlsx),c=>c.charCodeAt(0));
    return new File([bytes],"dataguard-"+key+"-"+version+".xlsx",{type:mime});
  }
  for (const id of Object.keys(roles)) ui(id).onclick=()=>{
    key=id;
    for (const other of Object.keys(roles)) ui(other).setAttribute("aria-pressed",String(id===other));
    return demo("fault");
  };
  for (const v of versions) ui(v).onclick=()=>key&&demo(v);
  source.onchange=()=>{
    if (!source.value) return demo(version);
    reset();
    ui("versions").hidden=true;
    ui("fields").hidden=false;
    note.textContent="Выберите дату в загруженной книге и пересчитайте показатели.";
  };
  day.oninput=reset;
  ui("preview").onclick=preview;
  ui("download").onclick=()=>{if (example&&!source.value) download(file());};
  ui("load").onclick=async()=>{
    if (!example||source.value||ui("load").disabled) return;
    const id=serial,account=session,method=key,period=example.day;
    ui("load").disabled=true;
    note.textContent="Сохраняю новую книгу в песочнице…";
    try {
      const book=await api("excel",file(),request.signal);
      if (id!==serial) return;
      await imported(book.id);
      if (account!==session||method!==key||selection()?.id!==book.id) return;
      day.value=period;
      await preview();
    } catch {
      error(id);
      if (id===serial) ui("load").disabled=false;
    }
  };
  ui("confirm").onclick=async()=>{
    if (!draft||ui("confirm").disabled||draft.profile!==selection()||draft.day!==day.value) return;
    const seconds=Number(ui("interval").value);
    if (!Number.isInteger(seconds)||seconds<5||seconds>86400||!ui("interval").reportValidity()) return;
    const id=serial,{token,profile,replacement}=draft;
    ui("confirm").disabled=true;
    draft=null;
    try {
      await api("rules/confirm",{token,interval_seconds:seconds,confirmed:true,boundary_ok:true,
        ...(replacement?{replace_method:true}:{})},request.signal);
      if (id!==serial) return;
      ui("consent").hidden=true;
      ui("tracking").hidden=!!replacement?.paused;
      ui("tracking").onclick=event=>{
        if (event.target.hash==="#file-versions"&&id===serial) selectBook?.(profile.id);
      };
      note.textContent=replacement?.paused?"Редакция утверждена. Мониторинг остаётся на паузе.":
        "Мониторинг включён. Первая проверка в очереди. Новые события появятся в ленте.";
      await refresh();
    } catch {
      if (id!==serial) return;
      ui("consent").hidden=true;
      note.textContent="Проверьте список активных правил. Если мониторинг не запустился, повторите предпросмотр.";
    }
  };
  clear();
  return {clear,sources};
}
