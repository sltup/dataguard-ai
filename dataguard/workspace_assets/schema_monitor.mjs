export function actionFor(row, enabled, interval, mode) {
  const {table, ticket, plan, existing} = row;
  if (existing) {
    const changed = existing.mode && existing.mode !== mode;
    if (!changed && enabled === existing.enabled && interval === existing.interval_seconds) return null;
    return {route:"monitor/settings", body:{table, enabled, interval_seconds:interval,
      ...(existing.revision ? {revision:existing.revision} : {}), ...(changed ? {mode} : {})}};
  }
  if (!enabled || !plan) return null;
  return {route:"monitor/schema/apply", body:{table, ticket, plan, mode, interval_seconds:interval}};
}

export function setupSchemaMonitor(api, profile, password, refresh) {
  const el = id => document.getElementById("schema-"+id);
  const dialog = el("dialog"), list = el("rows"), status = el("status");
  const apply = el("apply"), scan = el("scan"), all = el("all");
  let controller, source, rows = [], busy = false, stopped = false;
  function clear() {
    controller?.abort();
    controller = null;
    source = null;
    rows = [];
    list.replaceChildren();
    status.textContent = el("name").textContent = "";
    dialog.close();
  }
  function action(r) {
    return actionFor(r.item, r.enabled.checked, Number(r.interval.value), r.mode.value);
  }
  function buttons() {
    const changes = rows.filter(action);
    const fresh = rows.filter(r => r.item.plan);
    const pending = rows.filter(r => !r.item.existing && !r.item.plan);
    scan.hidden = busy || !pending.length;
    scan.textContent = "Распознать витрины · "+pending.length;
    all.disabled = busy || !fresh.length;
    all.checked = fresh.length > 0 && fresh.every(r => r.enabled.checked);
    all.indeterminate = !all.checked && fresh.some(r => r.enabled.checked);
    apply.disabled = busy || !changes.length;
    apply.textContent = "Подтвердить · "+changes.length;
    el("stop").hidden = !busy;
    el("close").disabled = busy;
    el("fields").disabled = busy;
    const added = changes.filter(r => !r.item.existing).length;
    const paused = changes.filter(r => r.item.existing && !r.enabled.checked && r.item.existing.enabled).length;
    el("summary").textContent = "Новых "+added+" · Изменений "+(changes.length-added)+" · Из них на паузу "+paused;
  }
  function node(tag, name, text) {
    const element = document.createElement(tag);
    element.className = name;
    if (text) element.textContent = text;
    return element;
  }
  function render(r) {
    const {item, note, enabled, interval, mode, description} = r;
    const old = item.existing;
    const info = old || item;
    const ready = Boolean(old || item.plan);
    enabled.disabled = interval.disabled = !ready;
    enabled.checked = old ? old.enabled : ready;
    interval.value = old?.interval_seconds ?? source.interval_seconds;
    mode.disabled = !ready || !info.checks?.length;
    mode.value = info.mode || (info.checks?.length ? "auto" : "basic");
    note.textContent = old ? ({scheduled:"По расписанию", paused:"На паузе", needs_secret:"Ждёт серверный секрет"}[old.status])
      : ready ? "Новая" : "Ожидает обзора";
    description.textContent = info.product || (old ? "Подключена ранее" : "Тип пока неизвестен");
    const explain = () => {
      const checks = mode.value === "auto" ? info.checks || [] : [];
      r.details.textContent = [...checks, ...(info.limited ? ["Ограниченная выборка"] : []),
        ...(info.columns_limited ? ["Не все столбцы доступны для сравнения"] : [])].join(" · ");
    };
    mode.onchange = explain;
    explain();
  }
  function makeRow(item) {
    const row = node("div","schema-row"), label = node("label","schema-title");
    const enabled = node("input",""), note = node("small",""), text = node("span","");
    enabled.type = "checkbox";
    text.append(node("strong","",item.table),note);
    label.append(enabled,text);
    const info = node("div",""), description = node("b",""), details = node("small","");
    info.append(description,details);
    const interval = node("input","");
    interval.type = "number";
    interval.min = 5;
    interval.max = 86400;
    interval.required = true;
    interval.setAttribute("aria-label","Интервал в секундах · "+item.table);
    const mode = node("select","");
    mode.setAttribute("aria-label","Проверки · "+item.table);
    mode.append(new Option("С продуктом","auto"),new Option("Базовые","basic"));
    row.append(label,info,mode,interval);
    list.append(row);
    const r = {item, enabled, note, interval, mode, description, details};
    render(r);
    return r;
  }
  async function run(saving) {
    if (busy) return;
    const batch = saving ? rows.filter(action) : rows.filter(r => !r.item.existing && !r.item.plan);
    if (saving && batch.some(r => !r.interval.reportValidity())) return;
    busy = true;
    stopped = false;
    buttons();
    const {signal} = controller;
    let done = 0, errors = 0;
    for (const r of batch) {
      if (stopped || signal.aborted) break;
      status.textContent = (saving ? "Применяю" : "Распознаю")+" · "+(done+errors+1)+" из "+batch.length;
      const {table, ticket} = r.item;
      const {route,body} = saving ? action(r) : {route:"monitor/schema/preview",body:{table,ticket}};
      try {
        const result = await api(route, {id:source.id,...body,
          ...(route === "monitor/settings" ? {} : {password:password()})}, signal);
        if (signal.aborted) return;
        if (saving) {
          r.item = {table, existing:result};
        } else Object.assign(r.item, result);
        render(r);
        done++;
      } catch (error) {
        if (signal.aborted) return;
        r.note.textContent = error.message || "Не удалось прочитать";
        errors++;
        if (error.status === 429 || errors >= 3) break;
      }
    }
    if (signal.aborted) return;
    busy = false;
    buttons();
    const left = batch.length - done - errors;
    status.textContent = (saving ? "Сохранено " : "Распознано ")+done+" · Ошибок "+errors+" · Осталось "+left;
    if (saving) refresh();
  }
  all.onchange = () => {
    for (const r of rows) if (r.item.plan) r.enabled.checked = all.checked;
    buttons();
  };
  list.oninput = buttons;
  list.onchange = buttons;
  scan.onclick = () => run(false);
  apply.onclick = () => run(true);
  el("stop").onclick = () => { stopped = true; status.textContent = "Завершаю текущее чтение…"; };
  el("close").onclick = clear;
  dialog.oncancel = event => {
    event.preventDefault();
    if (!busy) clear();
    else el("stop").click();
  };
  el("open").onclick = async () => {
    const selected = profile();
    if (!selected || dialog.open) return;
    controller = new AbortController();
    const {signal} = controller;
    busy = false;
    buttons();
    el("name").textContent = [selected.label, selected.schema].filter(Boolean).join(" · ");
    status.textContent = "Читаю каталог…";
    el("warning").hidden = true;
    dialog.showModal();
    try {
      const data = await api("monitor/schema/catalog", {id:selected.id, password:password()},signal);
      if (signal.aborted) return;
      source = {id:selected.id, interval_seconds:data.interval_seconds};
      rows = data.items.map(makeRow);
      el("warning").hidden = !data.limited;
      status.textContent = "Витрин в обзоре · "+rows.length;
      buttons();
    } catch (error) {
      if (!signal.aborted) status.textContent = error.message || "Каталог недоступен";
    }
  };
  return {clear};
}
