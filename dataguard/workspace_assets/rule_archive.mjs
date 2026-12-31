import { referenceLabel, sourceURL } from "./discovery.mjs";
import { showStoredMethod } from "./internal_reports.mjs";

const el = id => document.getElementById(id);
export function withdrawalCount(n) {
  if (!n) return "Открытых инцидентов нет";
  const noun = {one:"инцидент", few:"инцидента", many:"инцидентов"}[new Intl.PluralRules("ru").select(n)];
  return "Снять с контроля " + n + " " + noun;
}

function add(parent, tag, text="", name="") {
  const item = document.createElement(tag);
  item.textContent = text;
  if (name) item.className = name;
  parent.append(item);
  return item;
}

function source(parent, item) {
  const href = sourceURL(item);
  const label = add(parent, href ? "a" : "span", referenceLabel(item));
  if (href) {
    label.href = href;
    label.target = "_blank";
    label.rel = "noopener noreferrer";
  }
  if (item.digest) label.title = "SHA-256 · " + item.digest;
}

function entry(panel, x, reading, monitorTime) {
  const row = add(panel, "article", "", "edition");
  const kind = {repealed:"Основание утратило силу", amended:"Заменена редакцией №" + x.successor_id};
  const head = add(row, "header");
  const title = "Правило №" + x.rule_id + " · редакция №" + x.edition_id;
  add(head, "strong", title);
  const badge = x.superseded_at ? kind[x.archive_reason] || "Архив" : "Утверждена";
  add(head, "span", badge, x.superseded_at ? "retired" : "edition-current");
  const check = ({rows:"Количество строк", null_share:"Доля пропусков", value:"Значение поля",
    sum:"Сумма полей"})[x.kind] || "Условие";
  const parts = [x.report_date ? "Срез " + x.report_date : "Вся витрина"];
  if (x.method) parts.push(x.method.revision);
  if (x.op) parts.push(check + " " + x.op + " " + x.threshold);
  parts.push(reading(x));
  add(row, "p", parts.join(" · "));
  const time = ["Утверждена " + monitorTime(x.recorded_at)];
  if (x.checked_at) time.push("Проверена " + monitorTime(x.checked_at));
  if (x.superseded_at) time.push("В архиве с " + monitorTime(x.superseded_at));
  add(row, "small", time.join(" · "));
  if (x.method) showStoredMethod(row,x.method,add);
  if (x.evidence || x.candidate || x.notice) {
    const from = add(row, "div", "", "edition-links");
    if (x.evidence) source(from, x.evidence);
    else if (x.candidate) add(from, "span", "Ссылка не сохранена · " + x.candidate.slice(0,12));
    if (x.notice || x.repeal) {
      const on = x.effective_on || x.repeal?.effective_on;
      add(from, "span", "→ " + (x.notice ? "" : "отмена ") + (on ? "с " + on : ""));
      source(from, x.notice || x.repeal.notice);
    }
  }
}

export function setupArchive({api, monitorTime, reading, refreshMonitorList, message}) {
  const archive = el("rule-archive"), history = el("rule-history"), more = el("rule-history-more");
  const date = el("rule-archive-day"), known = el("rule-known-at"), only = el("rule-archived-only");
  const modal = el("rule-repeal"), search = el("repeal-search"), query = el("repeal-query");
  const choices = el("repeal-notices"), preview = el("repeal-preview"), state = el("repeal-state");
  const impact = el("repeal-impact"), approval = el("repeal-approval"), verified = el("repeal-verified");
  const when = el("repeal-date"), submit = el("repeal-confirm");
  let page = 0, cursor = null, version = 0, target, notice, plan, historyRequest;
  async function load(append=false) {
    const request = ++page;
    historyRequest?.abort();
    if (!append) {
      history.replaceChildren();
      cursor = null;
    }
    more.hidden = true;
    if (!archive.open) return;
    const params = new URLSearchParams();
    if (date.value) params.set("day", date.value);
    if (known.value) params.set("known_at", new Date(known.value).toISOString());
    if (only.checked) params.set("archived", "true");
    if (cursor) params.set("cursor", cursor);
    try {
      historyRequest = new AbortController();
      const result = await api("rules/history?" + params,undefined,historyRequest.signal);
      if (request !== page || !archive.open) return;
      for (const x of result.items) entry(history, x, reading, monitorTime);
      if (!history.childElementCount) add(history,"p","По выбранным условиям записей нет.");
      cursor = result.next_cursor;
      more.hidden = !cursor;
    } catch {
      if (request === page) add(history,"p","История недоступна. Повторите запрос.");
    }
  }
  archive.ontoggle = () => load();
  more.onclick = () => load(true);
  for (const control of [date, known, only]) control.onchange = () => load();

  function resetPlan() {
    version++;
    plan = null;
    state.textContent = "";
    approval.hidden = submit.disabled = true;
    verified.checked = false;
    impact.replaceChildren();
  }
  function resetSelection() {
    resetPlan();
    notice = null;
    choices.replaceChildren();
    preview.hidden = true;
    when.value = "";
  }
  function close() {
    resetSelection();
    target = null;
    search.reset();
    el("repeal-rule").textContent = "";
    if (modal.open) modal.close();
  }
  function open(item) {
    close();
    target = item;
    el("repeal-rule").textContent = "Правило №" + item.rule_id + " · " + item.summary +
      " · " + item.label + " · срез " + item.report_date;
    modal.showModal();
    query.focus();
  }
  modal.oncancel = close;
  el("repeal-close").onclick = close;
  query.oninput = resetSelection;
  when.oninput = resetPlan;
  search.onsubmit = async event => {
    event.preventDefault();
    resetSelection();
    const current = version;
    state.textContent = "Ищем в локальном архиве ведомства…";
    try {
      const {items} = await api("rules/notices", {rule_id:target.rule_id,query:query.value.trim()});
      if (current !== version) return;
      state.textContent = items.length ? "Проверьте, что отменён именно нужный пункт." :
        "Подходящего основания не найдено. Проверки продолжаются.";
      for (const item of items) {
        const card = add(choices, "article");
        source(card, item);
        const label = add(card,"label");
        const radio = add(label, "input");
        radio.type = "radio";
        radio.name = "notice";
        radio.onchange = () => {
          resetPlan();
          notice = item.id;
          when.value = "";
          preview.hidden = false;
          when.focus();
        };
        add(label, "span", item.text);
      }
    } catch (e) { if (current === version) state.textContent = e.message; }
  };
  preview.onsubmit = async event => {
    event.preventDefault();
    resetPlan();
    if (!notice || !when.value) return;
    const current = version;
    try {
      const p = await api("rules/repeal/preview", {rule_id:target.rule_id, effective_on:when.value, notice});
      if (current !== version) return;
      plan = p;
      add(impact,"strong",withdrawalCount(p.incidents));
      add(impact,"p",p.affected.length ? "Проверки в архиве за " + p.affected.join(", ") +
        (p.paused ? ". На паузе · " + p.paused : "") : "Существующие срезы останутся на контроле.");
      add(impact,"p","С " + p.effective_on + " для этой проверки понадобится новое основание. История сохранится.");
      const refs = add(impact,"div","","edition-links");
      source(refs, p.evidence);
      add(refs,"span","→");
      source(refs, p.notice);
      approval.hidden = false;
      approval.scrollIntoView({block:"nearest"});
    } catch (e) { if (current === version) state.textContent = e.message; }
  };
  verified.onchange = () => { submit.disabled = !plan || !verified.checked; };
  approval.onsubmit = async event => {
    event.preventDefault();
    if (!plan || !verified.checked || submit.disabled) return;
    const current = version;
    submit.disabled = true;
    try {
      await api("rules/repeal/confirm", {token:plan.token,confirmed:true});
      if (current !== version) return;
      close();
      message("Отмена подтверждена. История проверок сохранена.");
      await refreshMonitorList();
      if (archive.open) await load();
    } catch (e) {
      if (current !== version) return;
      resetPlan();
      state.textContent = e.message;
    }
  };
  return {open, refresh() { if (archive.open) void load(); }, clear() {
    page++;
    historyRequest?.abort();
    archive.open = false;
    date.value = known.value = "";
    only.checked = false;
    cursor = null;
    more.hidden = true;
    history.replaceChildren();
    close();
  }};
}
