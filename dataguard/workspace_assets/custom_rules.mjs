import {referenceLabel,sourceURL,reviewPanel,searchVerdict} from "./discovery.mjs";
import {setupArchive} from "./rule_archive.mjs";
export {referenceLabel,sourceURL};

export function confirmation(draft, answer, seconds) {
  if (!draft || !["yes", "no"].includes(answer) || draft.boundary_ok !== (answer === "yes")) {
    throw new Error("На границе получается другой ответ. Проверь знак сравнения и исправь условие.");
  }
  return { token: draft.token, confirmed: true, interval_seconds: Number(seconds), boundary_ok: answer === "yes" };
}

export function reading(item) {
  const labels = {pass: "Соблюдено", breach: "Нарушение", error: "Ошибка чтения", paused: "На паузе",
    pending: "Ожидает проверки", review: "Нужна сверка", unknown: "Нет данных"};
  if (item.form==="regulatory" || item.method?.authority) {
    labels.pass="Условие выполнено";
    labels.breach="Отклонение";
    labels.unknown="Без оценки";
  } else if (item.form==="internal"||item.method?.revision) {
    labels.pass="Расчёт подтверждён";
    labels.breach="Расхождение в расчёте";
    labels.unknown="Расчёт не подтверждён";
  }
  return [labels[item.status] || "Нет результата", item.detail].filter(Boolean).join(" · ");
}

export async function openSchema(api, editor, source, engine, password) {
  const {columns, limited} = await api("rules/schema", {...source, password});
  editor.open(source, engine, columns, {limited});
}

export function reference(item) {
  if (!item) return {};
  if (!/^[a-f0-9]{64}$/.test(item.id)) throw new Error("Повторите поиск источника.");
  return {candidate:item.id};
}

export function ticketTitle(ticket) {
  if (ticket.reason === "review") return "Нужна ручная сверка";
  return ticket.reason === "joint_conflict" ? "Условия невыполнимы вместе" : "Конфликт границ";
}

export function setupRules({ api, sourceLink, monitorTime, refreshMonitorList, message, atlas }) {
  const el = id => document.getElementById("rule-" + id);
  const editor = el("editor"), form = el("form"), verify = el("confirm"), note = el("note");
  const home = editor.nextElementSibling;
  let source = null, revision = 0, draft = null, rendered = "", session = 0;
  let selected = null, searchVersion = 0;
  const matches = el("matches");
  let monitors = [], ticketVersion = 0, ticketRequest;
  const states = {open:"Новая",reviewing:"В работе",check_scope:"Сверить периметр",
    check_units:"Сверить единицы",check_edition:"Сверить редакции",compatible:"Условия уточнены",escalated:"Передано эксперту"};
  const append = (parent,tag,text) => {
    const node = document.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  };
  async function tickets() {
    const version = ++ticketVersion;
    ticketRequest?.abort();
    ticketRequest = new AbortController();
    const {signal} = ticketRequest;
    try {
      const {staff} = await api("support/access",undefined,signal);
      if (version !== ticketVersion) return;
      const own = await api("rules/conflicts",undefined,signal);
      if (version !== ticketVersion) return;
      const queue = staff ? await api("support/tickets",undefined,signal) : {items:[]};
      if (version !== ticketVersion) return;
      el("support-link").hidden = el("support").hidden = !staff;
      if (!staff) atlas?.clear();
      el("personal").hidden = !own.items.length;
      for (const [section,items] of [["queue",queue.items],["tickets",own.items]]) {
        const panel = el(section);
        panel.replaceChildren();
        if (!items.length) panel.textContent = "Обращений пока нет.";
        for (const t of items) {
          const row = append(panel,"article","");
          append(row,"small","№ " + t.id.slice(0,8) + " · " + states[t.status]);
          append(row,"strong",ticketTitle(t));
          append(row,"p",t.conditions.join("  /  "));
          append(row,"small",(t.day || "Вся витрина") + (t.valid_from ? " · [" + t.valid_from + ", " + t.valid_to + ")" : ""));
          if (section !== "queue") {
            append(row,"small","Правила " + t.rules.join(", ") + " · мониторинг не приостановлен");
            continue;
          }
          if (atlas) {
            row.dataset.ticketId=t.id;
            const graph=append(row,"button","Схема конфликта");
            graph.type="button";graph.className="secondary";
            graph.onclick=()=>atlas.open(t.id);
          }
          const select=append(row,"select","");
          select.setAttribute("aria-label","Решение по заявке "+t.id.slice(0,8));
          for (const [id,label] of Object.entries(states)) if (id!=="open") select.add(new Option(label,id));
          const save=append(row,"button","Сохранить");
          save.className="secondary";
          save.onclick=async()=>{
            save.disabled=true;
            try {
              await api("support/update",{id:t.id,status:select.value,version:t.version});
            } catch {
              if (version===ticketVersion) message("Проверьте доступ и состояние заявки.",true);
            }
            if (version===ticketVersion) await tickets();
          };
        }
      }
    } catch {
      if (version!==ticketVersion) return;
      el("support").hidden=el("support-link").hidden=el("personal").hidden=true;
      atlas?.clear();
      el("queue").replaceChildren();
      el("tickets").replaceChildren();
    }
  }
  el("reload").onclick=tickets;
  const archive = setupArchive({api, monitorTime, reading, refreshMonitorList, message});

  function choose(item) {
    invalidate();
    selected = item;
    el("reference").hidden = !item;
    el("citation").textContent = item ? referenceLabel(item) : "";
    el("library").open = false;
    if (item) el("validity").open=true;
    el("text").focus();
  }
  el("detach").onclick = () => choose(null);
  el("search").addEventListener("input", () => { searchVersion++; matches.replaceChildren(); });
  el("search").addEventListener("submit", async event => {
    event.preventDefault();
    const version = ++searchVersion;
    matches.textContent = "Ищу в локальной библиотеке…";
    try {
      const params={query:el("query").value.trim(),authority:el("authority").value || null};
      const [conditions,properties,archive]=await Promise.allSettled([
        api("rules/candidates",params),
        api("rules/search",{...params,verify:el("verify-search").checked}),
        api("rules/discover",{...params,limit:5})
      ]);
      if (version !== searchVersion || !source) return;
      matches.replaceChildren();
      const line=(container,tag,text)=>{
        const part=document.createElement(tag);
        part.textContent=text;
        container.append(part);
        return part;
      };
      if (properties.status==="fulfilled") {
        const result=properties.value;
        line(matches,"strong",searchVerdict(result));
        if (result.items.length) {
          const variants=line(matches,"details","");
          line(variants,"summary","Свойства и признаки совпадения · "+result.items.length);
          for (const property of result.items) {
            const row=line(variants,"article","");
            line(row,"strong",property.title);
            line(row,"p",property.statement);
            if (property.english) {
              const details=line(row,"details","");
              line(details,"summary","English · "+property.english.title);
              line(details,"p",property.english.statement).lang="en";
            }
            line(row,"small",property.matched.join(" · "));
          }
        }
      } else line(matches,"p","Поиск по свойствам недоступен.");
      const items=conditions.value?.items || [];
      if (archive.status==="fulfilled") {
        const pane=reviewPanel(document,matches,archive.value,params,data=>api("rules/discover",data),
          ()=>version===searchVersion && Boolean(source),data=>api("rules/parallel",data));
        pane.open=!items.length;
      } else line(matches,"p","Широкий поиск по архиву недоступен.");
      line(matches,"h4","Кандидаты на проверку · "+items.length);
      if (!items.length) line(matches,"p",conditions.status==="fulfilled"?
        "Фрагментов для привязки нет. Посмотрите похожие места в архиве.":"Подбор условий временно недоступен.");
      for (const item of items) {
        const row = document.createElement("article");
        const heading = document.createElement("strong");
        heading.textContent = referenceLabel(item);
        const body = document.createElement("p");
        body.textContent = item.text;
        const select = document.createElement("button");
        select.type = "button";
        select.className = "secondary";
        select.textContent = "Связать с условием";
        select.onclick = () => { if (version === searchVersion) choose(item); };
        row.append(heading,body,select);
        const href = sourceURL(item);
        if (href) {
          const link = document.createElement("a");
          link.href = href;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          link.textContent = "Сверить источник ↗";
          row.append(link);
        }
        matches.append(row);
      }
    } catch {
      if (version === searchVersion) matches.textContent = "Поиск временно недоступен.";
    }
  });

  function status(text = "", error = false) {
    note.classList.toggle("error", error);
    note.textContent = text;
  }

  function invalidate() {
    revision++;
    draft = null;
    verify.hidden = true;
    verify.reset();
    el("preview").disabled = false;
    verify.querySelector("button").disabled = false;
    status();
  }

  function reset() {
    invalidate();
    selected = null;
    searchVersion++;
    el("reference").hidden = true;
    el("citation").textContent = "";
    el("library").open = false;
    el("search").reset();
    matches.replaceChildren();
    source = null;
    form.reset();
    el("validity").open=false;
    el("edit").replaceChildren();
    editor.open = false;
    editor.hidden = true;
    el("fields").hidden = true;
    el("fields").open = false;
    el("field-list").textContent = el("field-count").textContent = "";
    if (editor.parentElement === el("dock")) home.before(editor);
    el("extraction").hidden = true;
    el("column").replaceChildren();
    for (const key of ["examples", "target", "meaning", "policy", "example", "boundary"]) el(key).textContent = "";
  }

  function open(mart, engine, columns, schema = null) {
    reset();
    editor.hidden = !mart || !["duckdb", "postgres", "greenplum", "impala"].includes(engine);
    if (editor.hidden) return;
    source = { id: mart.id, table: mart.table };
    const selector=el("edit");
    selector.add(new Option("Новое правило",""));
    for (const m of monitors) if (m.id===mart.id && m.table===mart.table && m.report_date && (m.next_at || m.status==="paused"))
      selector.add(new Option("#"+m.rule_id+" · "+m.report_date+" · "+m.summary,m.rule_id));
    el("edit-label").hidden=selector.options.length<2;
    selector.onchange=()=>{
      const prior=monitors.find(m=>m.rule_id===Number(selector.value));
      if (!prior) return;
      el("validity").open=true;
      el("valid-from").value=prior.valid_from;
      el("valid-to").value=prior.valid_to||"";
      el(el("slice").hidden?"report-date":"date").value=prior.report_date;
    };
    const field = columns.find(c => /int|decimal|numeric|float|double|real/i.test(c.type))?.name;
    const example = "Доля пропусков в «" + (field || columns[0]?.name || "amount") + "» не более 5%";
    el("text").placeholder = example;
    el("examples").textContent = ["Количество строк не менее 100", example, field && "Значение «" + field + "» >= 0"]
      .filter(Boolean).join("   ·   ");
    if (schema) {
      el("dock").append(editor);
      editor.open = true;
      el("fields").hidden = false;
      el("field-count").textContent = mart.table + " · доступно полей " + columns.length
        + (schema.limited ? " · показана часть схемы" : "") + " · без чтения строк";
      el("field-list").textContent = columns.map(c => c.name + "   " + c.type).join("\n");
      el("text").focus({preventScroll: true});
      editor.scrollIntoView({block: "start"});
    }
    const distributed = ["impala", "greenplum"].includes(engine);
    el("slice").hidden = !distributed && !columns.some(c=>/^date$/i.test(c.type));
    el("report-label").hidden = !el("slice").hidden;
    el("column").required = el("date").required = distributed;
    el("column").add(new Option("Выбери поле DATE", ""));
    for (const c of columns) if (/^date$/i.test(c.type)) el("column").add(new Option(c.name, c.name));
    if (distributed && el("column").options.length === 1) status("В профиле нет поля DATE для безопасного среза.", true);
  }

  form.addEventListener("input", invalidate);
  el("file").addEventListener("change", async () => {
    const file = el("file").files[0];
    if (!source || !file) return;
    invalidate();
    const version = revision;
    el("file").value = "";
    el("preview").disabled = true;
    el("text").value = "";
    el("extraction").hidden = true;
    status("Читаю текст документа…");
    try {
      if (file.size > 1048576) throw new Error("Выбери документ размером до 1 МБ.");
      const data = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(",")[1]);
        reader.onerror = () => reject(new Error("Не удалось прочитать файл."));
        reader.readAsDataURL(file);
      });
      if (version !== revision) return;
      const result = await api("rules/document", {format: file.name.split(".").pop().toLowerCase(), data});
      if (version !== revision) return;
      el("text").value = result.text;
      el("extraction").hidden = false;
      status();
    } catch (e) {
      if (version === revision) status(e.message, true);
    } finally {
      if (version === revision) el("preview").disabled = false;
    }
  });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!source) return;
    invalidate();
    const version = revision;
    const text = el("text").value.trim();
    if (text.length > 700) return status("Оставь одно самостоятельное условие до 700 символов.", true);
    el("preview").disabled = true;
    status("Сверяю условие со схемой витрины…");
    try {
      const result = await api("rules/preview", {...source, ...reference(selected), text, advise: el("advise").checked,
        valid_from:el("valid-from").value,valid_to:el("valid-to").value,
        report_date:el("report-label").hidden?"":el("report-date").value,replaces:Number(el("edit").value)||null,
        day_column: el("column").value, day: el("date").value});
      if (version !== revision) return;
      if (result.status !== "ready") return status(result.question, true);
      draft = result;
      el("target").textContent = result.source + "   ·   " + result.scope;
      if (result.evidence) el("target").textContent += " · " + referenceLabel(result.evidence);
      el("meaning").textContent = result.summary;
      el("policy").textContent = result.policy;
      if (result.affected?.length) el("policy").textContent+=" Прежняя редакция останется в архиве. Срезы для замены — "+result.affected.join(", ")+".";
      if (result.paused?.length) el("policy").textContent+=" Останутся на паузе — "+result.paused.join(", ")+".";
      verify.querySelector("button").textContent = result.affected?.length
        ? "Подтвердить новую редакцию" : "Подтвердить и включить мониторинг";
      if (result.conflict) el("policy").textContent+=" "+result.conflict+" Проверки продолжат работу. Создадим заявку в поддержку.";
      el("example").textContent = result.examples;
      el("boundary").textContent = "При значении " + result.boundary + " всё в порядке?";
      verify.hidden = false;
      status();
      if (result.credential_env) {
        verify.querySelector("button").disabled = true;
        status("Перед включением задай секрет на сервере в переменной " + result.credential_env + " и повтори разбор.", true);
      }
    } catch (e) {
      if (version === revision) status(e.message, true);
    } finally {
      if (version === revision) el("preview").disabled = false;
    }
  });

  verify.addEventListener("submit", async event => {
    event.preventDefault();
    const version = revision;
    try {
      const body = confirmation(draft, el("answer").value, el("interval").value);
      verify.querySelector("button").disabled = true;
      const approval = await api("rules/confirm", body);
      if (version !== revision) return;
      invalidate();
      status(approval.queued ? "Редакция сохранена. На пересчёт поставлено " + approval.queued.length +
        ", на паузе " + approval.paused.length + ". " : "Мониторинг включён. Первая проверка поставлена в очередь. ");
      const link = document.createElement("a");
      link.href = "#rule-list-panel";
      link.textContent = "Мои правила ↗";
      note.append(link);
      await refreshMonitorList();
    } catch (e) {
      if (version === revision) status(e.message, true);
    } finally {
      if (version === revision) verify.querySelector("button").disabled = false;
    }
  });

  function render(items) {
    const signature = JSON.stringify(items);
    if (signature === rendered) return;
    rendered = signature;
    monitors=items;
    archive.refresh();
    if (items.length) tickets();
    const list = el("list");
    list.replaceChildren();
    el("list-panel").hidden = !items.length;
    for (const item of items) {
      const row = list.insertRow();
      const cell = (main, sub) => {
        const node = row.insertCell();
        node.append(main);
        const info = document.createElement("small");
        info.textContent = sub;
        node.append(info);
        return node;
      };
      cell(sourceLink(item.id, item.table, item.label), item.label);
      cell("#"+item.rule_id+" · "+item.summary, item.scope +
        (item.repealed_from ? " · отменено с " + item.repealed_from + ", этот срез сохранён" : ""));
      cell(reading(item), item.checked_at ? monitorTime(item.checked_at) : "").dataset.status = item.status;
      cell(item.interval_seconds + " с", item.next_at ? "Далее " + monitorTime(item.next_at * 1000) : "");
      const action = document.createElement("button");
      const paused = item.status === "paused";
      action.className = "secondary";
      action.textContent = paused ? "Возобновить" : "Пауза";
      action.addEventListener("click", async () => {
        const current = session;
        action.disabled = true;
        try {
          await api("rules/" + (paused ? "resume" : "pause"), {token: item.token});
          if (current === session) await refreshMonitorList();
        } catch (e) {
          if (current === session) message(e.message, true);
        } finally { action.disabled = false; }
      });
      const actions = row.insertCell();
      actions.append(action);
      if (item.report_date && item.candidate) {
        const repeal = document.createElement("button");
        repeal.className = "repeal-action";
        repeal.textContent = "Отмена по акту";
        repeal.onclick = () => archive.open(item);
        actions.append(repeal);
      }
    }
  }

  return { open, reset, render, tickets, clear() {
    session++; ticketVersion++; ticketRequest?.abort();
    archive.clear();
    reset(); render([]);
    el("support").hidden=el("support-link").hidden=el("personal").hidden=true;
    for (const id of ["queue","tickets","history"]) el(id).replaceChildren();
  } };
}

const cashResult = {
  format_match: "Формат соответствует XSD. Условия операции требуют отдельной сверки.",
  format_review: "XSD пройдена. Нужна сверка со стандартом.",
  format_error: "Ошибка формата XSD.",
  invalid_xml: "Проверьте синтаксис XML и кодировку. Ссылки на внешние ресурсы запрещены.",
  unsupported: "Ожидается заявка RequestRecDepCash или извещение NoticeRecDepCash из СТО БР НДО-1.0-2026.",
  unavailable: "Схемы ЦБ пока недоступны на этом сервере. Проверка не проведена."
};

export function setupCashXML(form, result, api) {
  const {message, compare} = form.elements;
  let active = false, pending = null;
  function clear() {
    pending?.abort();
    pending = null;
    result.textContent = "";
    compare.disabled = !active || !message.files.length;
  }
  message.addEventListener("change", clear);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const file = message.files[0];
    if (!active || !file || pending) return;
    if (!file.size || file.size > 524288) {
      result.textContent = "Выберите непустой XML до 512 КиБ.";
      return;
    }
    const job = new AbortController();
    pending = job;
    compare.disabled = true;
    result.textContent = "Сверяем с локальной схемой…";
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      if (job.signal.aborted) return;
      if (bytes.length !== file.size) throw new Error();
      let binary = "";
      for (let i=0; i<bytes.length; i+=8192) binary += String.fromCharCode(...bytes.subarray(i,i+8192));
      const data = await api("rules/cash-xml", {data: btoa(binary)}, job.signal);
      if (job.signal.aborted) return;
      const title = data.schema === "RequestRecDepCash" ? "Заявка · " :
        data.schema === "NoticeRecDepCash" ? "Извещение · " : "";
      const summary = Object.hasOwn(cashResult, data.status) ? cashResult[data.status] : cashResult.unavailable;
      result.textContent = title + [summary, ...(data.findings || []).map(item=>item.message)].join(" ");
    } catch {
      if (!job.signal.aborted) result.textContent = "Не удалось проверить XML. Повторите проверку позже.";
    } finally {
      if (pending === job) {
        message.value = "";
        pending = null;
      }
    }
  });
  return {setAccount(account) {
    active = Boolean(account);
    message.value = "";
    clear();
    compare.disabled = true;
  }};
}

export function statementOptions(cards, organization, day) {
  if (!/^\d{4}-12-31$/.test(day)) return [];
  const year=Number(day.slice(0,4));
  return cards.filter(card=>card.organization===organization && year>=card.since && year<=card.until);
}

// Only the authenticated, synthetic catalog is used here. Never combine this CSV with an uploaded row.
export function statementCSV(card, day) {
  if (!statementOptions([card],card.organization,day).length || card.example.length!==(card.previous?2:1))
    throw new Error("Пример для выбранной даты недоступен.");
  const columns = new Set();
  for (const row of card.example) {
    if (row.entity_id!=="demo" || row.unit!=="thousands" || row.currency!=="RUB")
      throw new Error("Неверные измерения примера.");
    for (const [k,v] of Object.entries(row)) {
      if (["entity_id","unit","currency","date"].includes(k)) continue;
      if (!/^r[12346][0-9]{3}$/.test(k) || !Number.isSafeInteger(v) || Math.abs(v)>1e8)
        throw new Error("Неизвестный показатель примера.");
      columns.add(k);
    }
  }
  const left="r"+card.formula.slice(0,4);
  if (!columns.has(left) || !Object.hasOwn(card.example[0],left)) throw new Error("Нет сравниваемого поля.");
  const year=Number(day.slice(0,4));
  const rows=[["entity_id","date","unit","currency",...columns]];
  for (const [index,delta] of [0,1,4].entries()) {
    for (const [period,row] of card.example.entries()) {
      rows.push(["demo-"+(index+1),(year-period)+"-12-31","thousands","RUB",
        ...Array.from(columns,code => !period && code===left ? row[code]+delta : row[code]??"")]);
    }
  }
  return "\uFEFF"+rows.map(row=>row.join(";")).join("\r\n")+"\r\n";
}
