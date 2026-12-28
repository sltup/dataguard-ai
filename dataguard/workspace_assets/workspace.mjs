import { setupSchemaMonitor } from "./schema_monitor.mjs";
import { showPreview } from "./file_preview.mjs";
import { setupOneCFiles } from "./one_c_files.mjs";
import { setupOneC } from "./one_c_demo.mjs";
import { openSchema, setupRules, setupCashXML, statementOptions, statementCSV } from "./custom_rules.mjs";
import { setupInvestigations } from "./investigations.mjs";
import { incidentCategory, attemptLabel, condition, historyStrip, renderBudget, renderDebt, renderSales, renderOverview, overviewStats, tip } from "./monitor_dashboard.mjs";
import { setupAgentPanel } from "./agent_panel.mjs";

const el = (id) => document.getElementById(id);
const analysis = el("analysis");
const add = el("add-connection");
const excelForm = el("excel-upload");
const dbtForm = el("dbt-import");
const historyForm = el("history-form");
const monthlyForm = el("monthly-form");
const riskForm = el("portfolio-risk-form");
const retryForm = el("job-retry");
const monitorSettings = el("monitor-settings");
const selection = el("pick-connection");
const oneC = setupOneC(api);
const oneCFiles = setupOneCFiles(api);
const rules = setupRules({ api, sourceLink, monitorTime, refreshMonitorList, message });
const cashXML = setupCashXML(el("cash-xml"), el("cash-xml-result"), api);
const investigations = setupInvestigations({ api, perform, message, submitAnalysis });
const agentPanel = setupAgentPanel({
  loadModels: () => api("agent/models"),
  search: (data, signal) => api("agent/search", data, signal),
  discover: data => api("rules/discover",data),
  parallel: data => api("rules/parallel",data),
  openSource: (fact) => perform(async () => {
    if (fact.kind === "sheet") {
      const profile = connections.find((item) => item.id === fact.ref && item.engine === "duckdb");
      if (!profile?.sheets.some((sheet) => sheet.table === fact.table)) throw new Error("Импорт недоступен.");
      const selected = { id: fact.ref, table: fact.table };
      const report = await api("profile", selected);
      selection.value = String(fact.ref);
      resetSelection();
      tableName.value = fact.table;
      activeMart = selected;
      renderReport(report);
      agentPanel.close();
      el("report-title").focus({ preventScroll: true });
      el("report").scrollIntoView({ block: "start" });
      message("Открыт текущий профиль листа.");
      return;
    }
    if (fact.kind === "monitor_event") {
      await openIncidentDetails(fact.incident_id);
      const event = el("incident-event-" + fact.ref);
      if (!event) return;
      agentPanel.close();
      event.focus({ preventScroll: true });
      event.scrollIntoView({ block: "center" });
      message("");
      return;
    }
    if (fact.kind === "job") {
      await openJob(fact.ref);
      el("analysis-jobs").scrollIntoView();
    } else {
      await investigations.open(fact.kind, fact.ref);
    }
    agentPanel.close();
  }),
});
const sourcePassword = analysis.elements.namedItem("password");
const schemaMonitor = setupSchemaMonitor(api, selectedProfile, () => sourcePassword.value, refreshMonitorList);
const tableName = analysis.elements.namedItem("table");
const number = new Intl.NumberFormat("ru");
const percent = new Intl.NumberFormat("ru", { style: "percent", maximumFractionDigits: 1 });
const riskPercent = new Intl.NumberFormat("ru", { style: "percent", maximumFractionDigits: 4 });
const engines = {
  postgres: "PostgreSQL", greenplum: "Greenplum", impala: "Impala", mysql: "MySQL",
  mariadb: "MariaDB", mssql: "SQL Server", oracle: "Oracle", sqlite: "SQLite", sqlalchemy: "SQLAlchemy", duckdb: "DuckDB",
};
const excelMime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
const dbtEngines = new Set(["postgres", "greenplum", "impala"]);
let connections = [];
let activeMart = null;
let activeMonitoring = null;
let activeMonitorDemo = null;
let dailyHistory = null;
let busy = false;
let signedIn = false;
let jobPoll;
let jobRefresh = 0;
let auditRefresh = 0;
let renderedJobs = "";
let pendingSubmission = null;
let monitorFeed;
let monitorReconnect;
let monitorRevision = 0;
let monitorListPoll;
let monitorListRevision = 0;
let renderedMonitors = "";
let editableMonitor = null;
let latestIncident = 0;
let selectedIncident = null;
let incidentDetailRevision = 0;
const monthlyStatuses = {
  anomaly: "Аномалия", normal: "В пределах порога", insufficient_history: "Мало данных",
  missing_target: "Нет отчёта за выбранный месяц", missing_previous: "Нет отчёта за предыдущий месяц",
  invalid_target: "Нет значения за выбранный месяц", invalid_previous: "Нет значения за предыдущий месяц",
  ambiguous_version: "Перекрываются версии соседних месяцев", ambiguous_target: "Несколько версий отчёта",
};
const monitorStatuses = { scheduled: "По расписанию", paused: "На паузе", needs_secret: "Ждёт серверный секрет" };

function message(text, error = false) {
  el("banner").textContent = text;
  el("banner").classList.toggle("error", error);
}

const recordTypes = {csv:"text/csv", json:"application/json", jsonl:"application/jsonl",
  ndjson:"application/x-ndjson", xml:"application/xml", xlsx:excelMime};
async function api(path, body, signal, replace, repairToken) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: body instanceof File ? {
      "Content-Type": recordTypes[body.name.split(".").pop().toLowerCase()], "X-DataGuard-Filename": encodeURIComponent(body.name),
      ...(repairToken ? { "X-DataGuard-Repair": repairToken } : {}),
      ...(replace ? { "X-DataGuard-Replace": replace } :
        { "X-DataGuard-Project": encodeURIComponent(excelForm.elements.project.value.trim()) }),
    } : { "Content-Type": "application/json" },
    body: body instanceof File ? body : JSON.stringify(body),
  };
  const response = await fetch("/api/" + path, { ...options, signal });
  const result = await response.json();
  if (!response.ok) {
    if (response.status === 401 && !signal?.aborted && !["login", "signup"].includes(path)) showAccount(null);
    throw Object.assign(new Error(result.error), {status:response.status});
  }
  return result;
}

function selectedProfile() {
  return connections.find((profile) => profile.id === Number(selection.value));
}

function controlState() {
  const selected = selection.value !== "";
  selection.disabled = busy || !connections.length;
  el("replace-file").querySelector("button").disabled = busy;
  for (const id of ["schema-open", "show-tables", "remove-connection", "analyze"]) el(id).disabled = busy || !selected;
  el("compare-history").disabled = busy || !activeMart || !historyForm.elements.day_column.value;
  el("track-mart").disabled = busy || !activeMart;
  el("pause-mart").disabled = busy || !activeMart;
  analysis.elements.use_model.disabled = busy || !selected;
  el("compare-monthly").disabled = busy || !activeMart || !monthlyForm.elements.metric.value;
  el("compare-cohort").disabled = el("compare-monthly").disabled;
  el("background-cohort").disabled = el("compare-monthly").disabled;
  el("start-portfolio-risk").disabled = busy || !activeMart;
  el("import-dbt").disabled = busy || !dbtEngines.has(selectedProfile()?.engine);
  el("schema-rule").hidden = !["impala", "greenplum"].includes(selectedProfile()?.engine);
  el("schema-rule").disabled = busy || !tableName.value.trim();
  el("inspect-dbt").disabled = busy || !tableName.value.trim();
  const file = ["sqlite", "duckdb"].includes(selectedProfile()?.engine);
  el("source-password-label").hidden = file;
  sourcePassword.disabled = busy || !selected || file;
  tableName.disabled = busy || !selected;
  for (const button of document.querySelectorAll("#auth button, #add-connection button, #excel-upload button, #logout")) {
    button.disabled = busy;
  }
  for (const control of document.querySelectorAll("#investigations button, #investigation-tool, #monitoring button, #monitor-settings input")) {
    control.disabled = busy;
  }
}

async function perform(task, pending = "Загружаю…") {
  if (busy) return;
  busy = true;
  controlState();
  message(pending);
  try {
    await task();
  } catch (error) {
    message(error.message || "Не удалось выполнить запрос.", true);
  } finally {
    busy = false;
    controlState();
  }
}

function showAccount(username) {
  signedIn = Boolean(username);
  highlightSection();
  el("signed-out").hidden = Boolean(username);
  el("signed-in").hidden = !username;
  el("account").hidden = !username;
  el("jobs-link").hidden = !username;
  el("monitors-link").hidden = !username;
  el("incidents-link").hidden = !username;
  el("investigations-link").hidden = !username;
  agentPanel.setAccount(username);
  cashXML.setAccount(username);
  if (username) rules.tickets();
  el("account-name").textContent = username || "";
  if (!username) {
    for (const id of ["stat-connections", "stat-watches", "stat-alerts"]) el(id).textContent = "—";
    schemaMonitor.clear();
    oneC.clear();
    oneCFiles.clear();
    rules.clear();
    monitorRevision += 1;
    clearTimeout(monitorReconnect);
    monitorFeed?.close();
    clearTimeout(monitorListPoll);
    monitorListRevision += 1;
    renderedMonitors = "";
    el("monitor-tip").hidden = el("monitor-charts").hidden = true;
    el("monitor-coverage").replaceChildren();
    el("monitor-activity").replaceChildren();
    el("monitor-list").replaceChildren();
    el("monitor-list-table").hidden = true;
    el("monitor-list-note").textContent = "Загружаю расписания…";
    closeMonitorSettings();
    el("monitor-incidents-rows").replaceChildren();
    el("monitor-incidents-table").hidden = true;
    el("monitor-live-note").textContent = "";
    el("incident-toast").hidden = true;
    latestIncident = 0;
    closeIncidentDetails();
    connections = [];
    analysis.elements.use_model.checked = false;
    investigations.reset();
    selection.replaceChildren();
    resetSelection();
    clearTimeout(jobPoll);
    jobRefresh += 1;
    renderedJobs = "";
    pendingSubmission = null;
    el("jobs-list").replaceChildren();
    el("jobs-table").hidden = true;
    el("job-result").hidden = true;
    el("portfolio-risk-result").hidden = true;
    el("job-history-result").hidden = true;
    el("jobs-note").textContent = "";
    excelForm.reset();
    auditRefresh += 1;
    el("excel-log").replaceChildren();
    el("excel-log-panel").hidden = true;
    closeRetry();
  } else {
    void refreshJobs();
    void refreshExcelLog();
    void startIncidentFeed();
    void refreshMonitorList();
  }
}

function highlightSection() {
  const current = location.hash || (signedIn ? "#monitoring" : "#connections");
  for (const item of document.querySelectorAll("nav a[href^='#']")) {
    item.classList.toggle("active", item.hash === current);
    if (item.hash === current) item.setAttribute("aria-current", "location");
    else item.removeAttribute("aria-current");
  }
}
window.addEventListener("hashchange", highlightSection);
window.addEventListener("scroll", () => { el("monitor-tip").hidden = true; }, true);
function monitorTime(value) {
  return value ? new Date(value).toLocaleString("ru", { dateStyle: "short", timeStyle: "medium" }) : "—";
}

function closeMonitorSettings() {
  editableMonitor = null;
  monitorSettings.hidden = true;
  el("monitor-edit-label").textContent = "";
  el("monitor-edit-status").textContent = "";
  monitorSettings.reset();
}

function showMonitorSettings(item) {
  editableMonitor = item;
  monitorSettings.hidden = false;
  el("monitor-edit-label").textContent = `${item.label} · ${item.table}`;
  el("monitor-edit-status").textContent = "";
  monitorSettings.elements.interval_seconds.value = item.interval_seconds;
  el("monitor-toggle").textContent = item.enabled ? "Приостановить" : "Возобновить";
}

function sourceLink(id, table, label) {
  const link = document.createElement("a");
  link.href = "#analysis";
  link.className = "source-link";
  link.textContent = table;
  link.addEventListener("click", event => {
    event.preventDefault();
    if (busy) return;
    if (!connections.some(p => p.id === id)) {
      message("Источник недоступен. Возможно, подключение удалено.", true);
      el("banner").scrollIntoView({ block: "center" });
      return;
    }
    selection.value = String(id);
    resetSelection();
    tableName.value = table;
    if (["duckdb", "sqlite"].includes(selectedProfile()?.engine)) analysis.requestSubmit();
    else {
      analysis.scrollIntoView({ block: "center" });
      sourcePassword.focus({ preventScroll: true });
    }
  });
  return tip(link, "Открыть источник · " + (label || connections.find(p => p.id === id)?.label || "Подключение") + " / " + table);
}

function renderMonitorList(items) {
  const rows = el("monitor-list");
  rows.replaceChildren();
  for (const item of items) {
    const row = rows.insertRow();
    const source = row.insertCell();
    source.append(sourceLink(item.id, item.table, item.label));
    const note = document.createElement("small");
    note.textContent = item.label;
    source.append(note);
    const state = condition(item);
    const badge = document.createElement("span");
    badge.className = "watch-state " + state;
    badge.textContent = { healthy: "Без сигналов", attention: "Есть сигналы", blocked: "Нужен доступ", paused: "На паузе" }[state];
    const detail = state === "blocked" ? item.credential_env : item.issues.join(", ");
    const status = row.insertCell();
    status.append(tip(badge, [monitorStatuses[item.status], detail, attemptLabel(item.last_attempt),
      "Последнее успешное чтение · " + monitorTime(item.last_observed_at)].filter(Boolean).join("\n")));
    if (item.last_attempt?.failures) {
      const failures = document.createElement("small");
      failures.textContent = "Сбоев подряд · " + item.last_attempt.failures;
      status.append(failures);
    }
    row.insertCell().append(historyStrip(item));
    const interval = document.createElement("button");
    interval.type = "button";
    interval.className = "source-link";
    const seconds = item.interval_seconds;
    interval.textContent = seconds % 3600 === 0 ? seconds / 3600 + " ч" : seconds % 60 === 0 ? seconds / 60 + " мин" : seconds + " с";
    interval.disabled = busy;
    interval.addEventListener("click", () => {
      showMonitorSettings(item);
      monitorSettings.elements.interval_seconds.focus();
    });
    row.insertCell().append(tip(interval, "Изменить интервал или приостановить мониторинг · " + item.table));
    const next = row.insertCell();
    next.textContent = item.next_at ? new Date(item.next_at).toLocaleTimeString("ru") : "—";
    if (item.next_at) tip(next, "Следующая проверка · " + monitorTime(item.next_at));
  }
  el("monitor-list-table").hidden = !items.length;
  if (editableMonitor && !items.some((item) => item.id === editableMonitor.id && item.table === editableMonitor.table)) {
    closeMonitorSettings();
  }
}

async function refreshMonitorList() {
  if (!signedIn) return;
  clearTimeout(monitorListPoll);
  const revision = ++monitorListRevision;
  try {
    const [overview, checks] = await Promise.all([api("monitor/overview"), api("rules")]);
    const items = overview.monitors;
    if (revision !== monitorListRevision) return;
    rules.render(checks);
    const rendered = JSON.stringify(overview);
    if (rendered !== renderedMonitors) {
      renderOverview(overview);
      const counts = overviewStats(items);
      el("stat-watches").textContent = String(items.length);
      el("stat-alerts").textContent = String(counts.attention);
      renderMonitorList(items);
      renderedMonitors = rendered;
    }
    el("monitor-list-note").textContent = items.length ? "Наведи на отметку для деталей. Нажми на интервал, чтобы его изменить." : "Подключи мониторинг из профиля витрины.";
  } catch {
    if (revision !== monitorListRevision) return;
    el("monitor-list-note").textContent = "Не удалось обновить расписания. Повторяю запрос.";
  } finally {
    if (revision === monitorListRevision) monitorListPoll = setTimeout(refreshMonitorList, 4000);
  }
}

async function updateMonitorSettings(watch, changes) {
  const item = await api("monitor/settings", { id: watch.id, table: watch.table, ...changes });
  if (activeMonitoring && activeMart?.id === item.id && activeMart.table === item.table) {
    renderMartMonitor({ ...activeMonitoring, interval_seconds: item.interval_seconds, schedule_status: item.status,
      credential_env: item.credential_env }, activeMonitorDemo);
  }
  await refreshMonitorList();
  return item;
}

monitorSettings.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!editableMonitor || busy) return;
  const interval_seconds = Number(monitorSettings.elements.interval_seconds.value);
  const toggling = event.submitter?.value === "toggle";
  const watch = editableMonitor;
  perform(async () => {
    const changes = toggling ? { interval_seconds, enabled: !watch.enabled } : { interval_seconds };
    const item = await updateMonitorSettings(watch, changes);
    showMonitorSettings(item);
    el("monitor-edit-status").textContent = toggling && !item.enabled ? "Плановые проверки приостановлены." : "Расписание сохранено.";
    message("");
  });
});
el("monitor-edit-close").addEventListener("click", closeMonitorSettings);

function addIncident(event, live) {
  latestIncident = Math.max(latestIncident, event.id);
  const rows = el("monitor-incidents-rows");
  const status = event.status === "opened" ? "Открыт" : "Устранён";
  const row = rows.insertRow(0);
  for (const cell of [event.table_name, event.label, status, new Date(event.observed_at).toLocaleString("ru")]) {
    row.insertCell().textContent = cell;
  }
  row.cells[2].className = event.status === "opened" ? "attention" : "positive";
  if (event.source_id) row.cells[0].replaceChildren(sourceLink(event.source_id, event.table_name, event.source_label));
  const subtitle = document.createElement("small");
  subtitle.textContent = event.source_label || "Архив";
  row.cells[0].append(subtitle);
  const open = document.createElement("a");
  open.className = "source-link";
  open.href = "#incident-details";
  open.textContent = incidentCategory(event.code) + " · " + event.label;
  open.addEventListener("click", e => {
    e.preventDefault();
    void openIncidentDetails(event.incident_id);
  });
  row.cells[1].replaceChildren(tip(open, "Открыть карточку №" + event.incident_id + " · " + event.label));
  if (rows.rows.length > 50) rows.deleteRow(-1);
  el("monitor-incidents-table").hidden = false;
  if (live) {
    void refreshMonitorList();
    el("monitor-live-note").textContent = `${status} · ${event.table_name} · ${event.label}`;
    const toast = el("incident-toast");
    toast.dataset.status = event.status;
    toast.dataset.incidentId = event.incident_id;
    toast.hidden = false;
    el("incident-toast-text").textContent = el("monitor-live-note").textContent;
    if (activeMart?.id === event.source_id && !el("demo-stage-panel").hidden) {
      if ((activeMonitorDemo === "budget" && event.code === "budget_variance")
          || (["debt", "sales"].includes(activeMonitorDemo) && event.code === "accounting_findings")) {
        const mart = activeMart;
        const demo = activeMonitorDemo;
        void api("profile", mart).then(report => {
          if (signedIn && activeMart === mart && activeMonitorDemo === demo) {
            if (demo === "budget") renderBudget(report.budget, report.accounting, appendRow);
            else if (demo === "sales") renderSales(report.sales, report.accounting);
            else renderDebt(report.debt, report.accounting);
            renderChecks(report);
          }
        }).catch(() => {
          if (activeMart === mart) el("demo-stage-note").textContent = "Открой профиль повторно, чтобы обновить расчёт.";
        });
      }
      el("demo-stage-note").textContent = event.status === "opened"
        ? "Инцидент получен. Опубликуй исправленную книгу." : "Мониторинг подтвердил исправление.";
    }
    if (selectedIncident === event.incident_id) void openIncidentDetails(event.incident_id, false);
  }
}

el("dismiss-incident").addEventListener("click", () => { el("incident-toast").hidden = true; });
el("incident-toast-text").addEventListener("click", (event) => {
  event.preventDefault();
  const toast = el("incident-toast");
  toast.hidden = true;
  agentPanel.close();
  void openIncidentDetails(Number(toast.dataset.incidentId));
});
el("close-incident-details").addEventListener("click", closeIncidentDetails);

function closeIncidentDetails() {
  selectedIncident = null;
  incidentDetailRevision += 1;
  el("incident-details").hidden = true;
}

async function openIncidentDetails(id, focus = true) {
  const revision = ++incidentDetailRevision;
  selectedIncident = id;
  const panel = el("incident-details");
  const title = el("incident-detail-title");
  const timeline = el("incident-detail-timeline");
  const status = el("incident-detail-status");
  if (focus) {
    title.textContent = "Карточка инцидента";
    el("incident-detail-summary").textContent = "";
    timeline.replaceChildren();
    el("incident-detail-actions").hidden = true;
    status.textContent = "Загружаю ход проверки…";
    panel.hidden = false;
    title.focus({ preventScroll: true });
    panel.scrollIntoView({ block: "start" });
  }
  try {
    const detail = await api("monitor/incidents/" + id);
    if (revision !== incidentDetailRevision) return;
    title.textContent = detail.label;
    const summary = el("incident-detail-summary");
    summary.replaceChildren(detail.source_id ? sourceLink(detail.source_id, detail.table_name, detail.source_label)
      : detail.table_name);
    summary.append(" · " + (detail.source_label || "Архив") + " · Инцидент " + detail.id);
    status.textContent = detail.status === "opened" ? "Открыт" : "Устранён · подтверждено повторной проверкой";
    timeline.replaceChildren();
    for (const event of detail.timeline) {
      const item = document.createElement("li");
      item.id = "incident-event-" + event.id;
      item.tabIndex = -1;
      const stage = document.createElement("strong");
      stage.textContent = (event.status === "opened" ? "Обнаружение" : "Проверка восстановления")
        + " · " + new Date(event.observed_at).toLocaleString("ru");
      item.append(stage);
      for (const text of event.summary?.length ? event.summary : ["Для этого события сохранены время и статус."]) {
        const line = document.createElement("p");
        line.textContent = text;
        item.append(line);
      }
      timeline.append(item);
    }
    const askAgent = el("ask-incident-agent");
    askAgent.onclick = () => agentPanel.openIncident(detail, askAgent);
    el("incident-detail-actions").hidden = false;
    el("incident-recover-link").hidden = detail.status !== "opened" || activeMart?.id !== detail.source_id
      || el("demo-stage-panel").hidden;
  } catch (error) {
    if (revision === incidentDetailRevision) status.textContent = error.message || "Карточка недоступна.";
  }
}

async function startIncidentFeed(continuing = false) {
  const revision = ++monitorRevision;
  monitorFeed?.close();
  clearTimeout(monitorReconnect);
  try {
    const history = await api("monitor/incidents" + (continuing ? "?after=" + latestIncident : ""));
    if (revision !== monitorRevision) return;
    if (!continuing) {
      el("monitor-incidents-rows").replaceChildren();
      el("monitor-incidents-table").hidden = true;
      latestIncident = 0;
    }
    el("monitor-live-note").textContent = history.length || latestIncident ? "" : "Событий пока нет. Новые инциденты появятся здесь автоматически.";
    for (const event of history) addIncident(event, continuing);
    monitorFeed = new EventSource("/api/monitor/events?after=" + latestIncident);
    monitorFeed.onopen = () => { if (revision === monitorRevision) el("monitor-feed-status").textContent = "Лента подключена"; };
    monitorFeed.addEventListener("one-c-changed", event => {
      if (revision === monitorRevision) {
        oneC.changed(Number(event.data));
        oneCFiles.changed(Number(event.data));
      }
    });
    monitorFeed.addEventListener("incident", (message) => {
      if (revision !== monitorRevision) return;
      const event = JSON.parse(message.data);
      if (event.id > latestIncident) addIncident(event, true);
    });
    monitorFeed.onerror = () => {
      if (revision !== monitorRevision) return;
      oneC.disconnected();
      oneCFiles.disconnected();
      el("monitor-feed-status").textContent = "Восстанавливаю соединение";
      if (monitorFeed.readyState === EventSource.CLOSED) {
        monitorReconnect = setTimeout(() => startIncidentFeed(true), 2000);
      }
    };
  } catch {
    if (revision !== monitorRevision) return;
    el("monitor-feed-status").textContent = "Не удалось открыть ленту. Повторяю подключение.";
    monitorReconnect = setTimeout(() => startIncidentFeed(continuing), 2000);
  }
}

function resetSelection() {
  rules.reset();
  clearFinance(true);
  activeMart = null;
  activeMonitoring = null;
  activeMonitorDemo = null;
  dailyHistory = null;
  monthlyForm.elements.client_id.value = "";
  sourcePassword.value = "";
  tableName.value = "";
  el("table-names").replaceChildren();
  el("table-list-info").hidden = true;
  el("report").hidden = true;
  renderDbtLineage(null);
  const profile = selectedProfile();
  dbtForm.reset();
  el("dbt-import-panel").hidden = !dbtEngines.has(profile?.engine);
  el("inspect-dbt").hidden = !dbtEngines.has(profile?.engine);
  el("dbt-profile-note").textContent = profile ? "Загрузи оба файла из одной сборки для подключения «" + profile.label + "»." : "";
  const sandbox = profile?.engine === "duckdb";
  const source = ["sqlite", "duckdb"].includes(profile?.engine) ? profile.database : profile && profile.host + ":" + profile.port;
  el("connection-recap").textContent = profile
    ? [engines[profile.engine], source, sandbox ? number.format(profile.sheets.length) + " табл." : profile.schema || profile.database].join(" · ")
    : "Добавь подключение для начала.";
  const versions = profile?.versions ?? [];
  el("replace-file").reset();
  el("file-versions").hidden = !profile?.revision;
  el("file-versions").open = false;
  el("version-summary").textContent = "Версия " + (versions.at(-1)?.number ?? 1) + " · Обновить файл";
  el("replace-file").elements.replacement.accept = "." + (profile?.label.split(".").pop().toLowerCase() || "xlsx");
  el("version-history").replaceChildren(...versions.slice().reverse().map((entry) => {
    const line = document.createElement("li");
    const date = entry.uploaded_at ? new Date(entry.uploaded_at * 1000).toLocaleString("ru") : "Дата неизвестна";
    line.textContent = "№" + entry.number + " · " + entry.filename + " · " + number.format(entry.rows) + " строк · " + date;
    if (entry.duplicates_removed || entry.currencies_filled) {
      const checks = {passed:"успешна", failed:"не пройдена", pending:"ожидается", superseded:"версия сменилась до проверки"};
      const edit = entry.currencies_filled
        ? `заполнено ${entry.currency} · ${entry.currencies_filled} (${entry.currency_basis === "default" ? "по умолчанию" : "по заголовкам"})`
        : "удалено повторов " + entry.duplicates_removed;
      line.textContent += " · " + edit + " · первая проверка " + (checks[entry.first_check] ?? "ожидается");
    }
    return line;
  }));
  el("remove-connection").textContent = sandbox ? "Удалить импорт" : "Удалить подключение";
  if (sandbox) {
    el("table-names").replaceChildren(...profile.sheets.map((sheet) => new Option(sheet.table, sheet.table)));
    tableName.value = profile.sheets[0]?.table ?? "";
  }
  controlState();
}

async function refreshConnections(preferred) {
  connections = await api("connections");
  el("stat-connections").textContent = String(connections.length);
  investigations.sources(connections);
  agentPanel.setSources(connections);
  selection.replaceChildren(...connections.map((item) =>
    new Option(item.label + " · " + engines[item.engine], String(item.id))));
  if (connections.length === 0) {
    selection.add(new Option("Нет подключений", ""));
    el("connection-setup").open = true;
  } else if (preferred) {
    el("connection-setup").open = false;
  }
  if (preferred) selection.value = String(preferred);
  resetSelection();
}

function appendRow(id, values) {
  const row = el(id).insertRow();
  for (const value of values) row.insertCell().textContent = value ?? "—";
  return row;
}

async function refreshExcelLog() {
  const revision = ++auditRefresh;
  try {
    const events = await api("import-log");
    if (!signedIn || revision !== auditRefresh) return;
    el("excel-log").replaceChildren();
    for (const event of events) {
      appendRow("excel-log", [
        event.resource, { imported: "Загружен", rejected: "Ошибка", removed: "Удалён" }[event.status],
        event.sheets == null ? null : number.format(event.sheets), event.rows == null ? null : number.format(event.rows),
        new Date(event.created_at * 1000).toLocaleString("ru"),
      ]);
    }
    el("excel-log-panel").hidden = events.length === 0;
  } catch {
    if (signedIn && revision === auditRefresh) el("excel-log-panel").hidden = true;
  }
}

function setOptions(select, columns, placeholder, initial) {
  select.replaceChildren(new Option(placeholder, ""), ...columns.map(({ name, type }) =>
    new Option(name + " · " + type, name)));
  if (initial) select.value = initial.name;
}

function prepareHistory(report) {
  dailyHistory = null;
  el("history-result").hidden = true;
  const byName = (column) => column.name.toLowerCase();
  const supportedDates = new Set((report.temporal?.columns ?? []).filter((field) => field.history_supported)
    .map((field) => field.column));
  const dates = report.columns.filter((column) => supportedDates.has(column.name));
  const preferredDay = dates.find((column) => column.name === report.temporal?.suggested_history_column);
  const identifiers = report.columns.filter((column) => column.kind !== "opaque");
  const preferredNull = identifiers.find((column) => /^(contract_id|loan_id|deposit_id|account_id|event_id)$/i.test(column.name));
  const amounts = report.columns.filter((column) => column.kind === "numeric");
  const preferredMean = amounts.find((column) => ["outstanding_principal", "principal_balance", "deposit_balance", "amount", "amount_minor", "balance"].includes(byName(column)));
  setOptions(historyForm.elements.day_column, dates, "Выбери колонку даты", preferredDay);
  setOptions(historyForm.elements.null_column, identifiers, "Без доли NULL", preferredNull);
  setOptions(historyForm.elements.mean_column, amounts, "Без среднего", preferredMean);
  historyForm.elements.date.value = "";
  controlState();
}

function renderTemporal(temporal) {
  const roles = {
    reporting: "Отчётный срез", event: "Событие или проводка", ingestion: "Загрузка или публикация",
    recorded: "Версия доступна с", superseded: "Версия доступна до", valid_from: "Действует с",
    valid_to: "Действует до", contract_start: "Открытие договора", maturity: "Окончание договора",
    unassigned: "Роль не определена",
  };
  const formats = {
    date: "DATE", iso_date: "YYYY-MM-DD", dotted_date: "ДД.ММ.ГГГГ", timestamp: "Дата и время",
    month: "YYYY-MM", compact_date: "YYYYMMDD",
  };
  const cadence = {
    monthly_period: "Месяц", month_end: "Конец месяца", quarter_end: "Конец квартала",
    year_end: "Конец года", period_end: "Закрытие периода",
  };
  const note = {
    suggested: "Для сравнения с историей предложена отчётная колонка.",
    multiple_cutoffs: "Есть несколько отчётных дат. Выбери нужный срез для сравнения с историей.",
    needs_conversion: "Отчётная дата требует приведения к DATE или YYYY-MM-DD для дневной истории.",
    needs_role: "Отчётная дата не определена. В общем мониторинге используется время наблюдения.",
    needs_confirmation: "Агент предложил отчётную дату. Выбери её в форме сравнения, если она соответствует нужному срезу.",
  };
  el("temporal-note").textContent = note[temporal?.status] || note.needs_role;
  el("temporal-fields").replaceChildren();
  for (const field of temporal?.columns ?? []) {
    const role = roles[field.role] + (field.inferred ? " · предложено агентом" : "");
    appendRow("temporal-fields", [field.column, role, field.formats.map((key) => formats[key]).join(", ") || "—",
      cadence[field.cadence], `${field.parsed} из ${field.observed}`]);
  }
  el("temporal-table").hidden = !temporal?.columns.length;
}

function renderMartMonitor(monitoring, demo) {
  activeMonitoring = monitoring;
  activeMonitorDemo = demo;
  const button = el("track-mart");
  const paused = monitoring?.schedule_status === "paused";
  button.textContent = paused ? "Возобновить мониторинг"
    : monitoring?.interval_seconds ? "Сохранить интервал" : "Подключить мониторинг";
  el("pause-mart").hidden = !monitoring?.interval_seconds || paused;
  el("monitor-schedule").elements.interval_seconds.value = monitoring?.interval_seconds ?? (demo ? 5 : 30);
  el("demo-stage-panel").hidden = !(demo && monitoring?.schedule_status === "scheduled");
  if (!el("demo-stage-panel").hidden) {
    el("demo-stage-note").textContent = "Мониторинг запущен. Воспроизведи сбой и дождись инцидента.";
  }
  if (!monitoring) {
    el("mart-monitor-note").textContent = "Сохраняет схему и полный объём строк при чтении витрины.";
    return;
  }
  const changes = { schema_changed: "изменилась схема", row_count_changed: "изменилось число строк",
    accounting_findings_changed: "изменилось число финансовых сигналов" };
  const signals = monitoring.last_change?.codes.map((code) => changes[code]).join(", ");
  const lastChange = signals ? ` Последнее изменение · ${new Date(monitoring.last_change.at).toLocaleString("ru")} · ${signals}.` : "";
  const count = monitoring.row_count == null ? "Полный объём за пределами выборки." : `Строк ${number.format(monitoring.row_count)}.`;
  const schedule = monitoring.schedule_status === "needs_secret"
    ? ` Для фоновых проверок задай ${monitoring.credential_env} в окружении сервера.`
    : paused ? ` На паузе. Сохранён интервал ${monitoring.interval_seconds} с.`
      : monitoring.interval_seconds ? ` Проверка каждые ${monitoring.interval_seconds} с.` : " Проверка по запросу.";
  el("mart-monitor-note").textContent = `Наблюдений ${monitoring.observations}. ${count}` + schedule + lastChange;
}

function renderAccounting(accounting) {
  el("checks-heading").textContent = accounting ? "Бухгалтерские проверки" : "Проверки продукта";
  el("accounting-panel").hidden = !accounting;
  el("accounting-months").replaceChildren();
  el("accounting-periods").hidden = !accounting?.periods.length;
  if (!accounting) return;
  const coverage = accounting.complete ? "Проверен весь лист" : "Проверена часть листа";
  const currency = {
    default: " Валюта по умолчанию — RUB.",
    header: ` Валюта из заголовков — ${accounting.fixed_currency}.`,
    conflicting_headers: " Заголовки указывают разные валюты. Для расчёта нужна колонка валюты.",
  }[accounting.currency_basis] || "";
  const layout = {
    paired: "Дебет и кредит указаны в одной строке.",
    split: "Баланс сверяется по документу, дате и валюте.",
    in_out: "Поступления и выплаты указаны в отдельных колонках.",
    signed: "Знак суммы определяет направление денежного потока.",
  }[accounting.mode];
  const recent = accounting.periods.slice(-120);
  const periods = recent.length < accounting.periods.length ? " Показаны последние 120 строк по месяцам и валютам." : "";
  el("accounting-note").textContent = `${coverage} · строк ${number.format(accounting.rows)}. ${layout}${currency}${periods}`;
  for (const period of recent) {
    appendRow("accounting-months", [period.month, period.currency, period.inflow, period.outflow, period.net]);
  }
}

function renderRoleResolution(resolution) {
  const field = el("role-resolution");
  const roles = {
    reporting: "отчётная дата", event: "дата операции", ingestion: "дата загрузки", date: "дата движения",
    outstanding_principal: "основной долг", deposit_balance: "остаток вклада", available_balance: "доступный остаток",
    authorization_amount: "сумма авторизации", payment_amount: "сумма платежа", exchange_rate: "курс",
    instrument_price: "цена инструмента", guarantee_amount: "сумма гарантии", amount: "сумма проводки",
    debit_amount: "сумма дебета", credit_amount: "сумма кредита", inflow: "поступления",
    outflow: "выплаты", cash_amount: "сумма движения денег",
  };
  const notes = {
    not_needed: "Профиль рассчитан по правилам DataGuard.",
    unavailable: "Локальный агент недоступен. Профиль рассчитан по правилам DataGuard.",
    rejected: "Ответ агента вышел за пределы допустимых ролей. Профиль рассчитан по правилам DataGuard.",
    uncertain: "Не знаю. Для уточнения ролей агенту не хватило признаков.",
  };
  const selected = resolution?.bindings.map(({ column, role }) => `${column} → ${roles[role] ?? role}`).join(" · ");
  const text = selected ? "Предложение агента · " + selected : notes[resolution?.status] || "";
  field.textContent = text;
  field.hidden = !text;
}

function prepareMonthly(report) {
  const { supported, schema_issues: issues } = report.monthly_reporting;
  el("monthly-panel").hidden = !supported;
  el("monthly-result").hidden = true;
  el("cohort-result").hidden = true;
  monthlyForm.elements.client_id.value = "";
  monthlyForm.elements.parquet.checked = false;
  const metrics = report.columns.filter((column) => column.kind === "numeric");
  monthlyForm.hidden = issues.length > 0 || metrics.length === 0;
  el("monthly-note").textContent = issues.length
    ? "Для анализа нужны поля " + issues.join(", ") + "."
    : metrics.length === 0
      ? "Нужен числовой показатель в витрине."
      : "Проверь отклонения у одного клиента или массовые сдвиги по витрине.";
  if (monthlyForm.hidden) return;
  setOptions(monthlyForm.elements.metric, metrics, "Выбери показатель");
  const now = new Date();
  monthlyForm.elements.date.value = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 0))
    .toISOString().slice(0, 10);
  monthlyForm.elements.as_of.value = now.toISOString().slice(0, 19);
}

function renderMonthly(report) {
  const pointLabels = {
    observed: "Доступна", missing: "Отсутствует", invalid: "Значение отсутствует или некорректно",
    ambiguous: "Несколько версий",
  };
  const details = [report.as_of.replace("+00:00", " UTC"), "изменений в истории " + report.baseline_changes];
  if (report.change !== null) details.push("нормализованное изменение " + percent.format(report.change));
  if (report.threshold !== null) {
    details.push("медиана " + percent.format(report.median_change));
    details.push("порог отклонения " + percent.format(report.threshold));
  }
  el("monthly-result-title").textContent = report.metric + " · " + report.date;
  el("monthly-summary").textContent = details.join(" · ");
  const badge = el("monthly-badge");
  badge.textContent = "Месяц к месяцу · " + monthlyStatuses[report.status];
  badge.classList.toggle("alert", ["anomaly", "ambiguous_version"].includes(report.status));
  const { seasonal, cusum } = report.models;
  const forecast = [];
  if (seasonal.forecast != null) forecast.push("ожидалось " + seasonal.forecast);
  if (seasonal.residual != null) forecast.push("нормализованное отклонение " + percent.format(seasonal.residual));
  if (seasonal.calibration_months != null) forecast.push("месяцев калибровки " + seasonal.calibration_months);
  const accumulation = [];
  if (cusum.score != null) {
    accumulation.push("оценка " + number.format(cusum.score) + " · порог " + number.format(cusum.threshold));
    accumulation.push("месяцев подряд " + cusum.consecutive_months);
    accumulation.push(cusum.baseline === "seasonal" ? "с поправкой на сезонность" : "относительно прежнего уровня");
    if (cusum.direction) accumulation.push(cusum.direction === "up" ? "рост" : "снижение");
  }
  el("monthly-models").replaceChildren();
  for (const [label, model, explanation] of [
    ["Сезонный прогноз", seasonal, forecast], ["Устойчивый сдвиг · CUSUM", cusum, accumulation],
  ]) {
    const row = appendRow("monthly-models", [label, monthlyStatuses[model.status], explanation.join(" · ") || "—"]);
    row.cells[1].classList.toggle("alert", model.status === "anomaly");
  }
  el("monthly-points").replaceChildren();
  for (const point of [...report.points].reverse()) {
    appendRow("monthly-points", [point.date, point.value, pointLabels[point.status]]);
  }
  el("monthly-result").hidden = false;
}

function renderCohort(report, panel = "cohort") {
  const coverage = report.coverage;
  el(panel + "-title").textContent = report.mart + " · " + report.metric + " · " + report.previous_date + " — " + report.date;
  el(panel + "-coverage").textContent = [
    report.as_of.replace("+00:00", " UTC"),
    "клиентов с единственным отчётом " + number.format(coverage.previous) + " → " + number.format(coverage.current),
    "новых отчётов " + number.format(coverage.new_reports),
    "перекрывающихся версий " + number.format(coverage.ambiguous_pairs),
    "пар без показателя " + number.format(coverage.invalid_metric_pairs),
  ].join(" · ");
  el(panel + "-signals").replaceChildren();
  for (const signal of report.signals) {
    const title = signal.id === "common_scale"
      ? "Общая смена масштаба" + (signal.factor ? " · ×" + number.format(signal.factor) : "")
      : "Пропуск отчёта";
    const row = appendRow(panel + "-signals", [
      title, monthlyStatuses[signal.status], number.format(signal.matches) + " / " + number.format(signal.comparable),
      signal.share == null ? "—" : percent.format(signal.share), percent.format(signal.threshold),
    ]);
    row.cells[1].classList.toggle("alert", signal.status === "anomaly");
  }
  el(panel + "-result").hidden = false;
}

function preparePortfolioRisk(report) {
  const { supported, schema_issues: issues } = report.portfolio_risk;
  el("portfolio-risk").hidden = !supported;
  riskForm.hidden = issues.length > 0;
  el("portfolio-risk-note").textContent = issues.length
    ? "Для сверки добавь поля нужных типов " + issues.join(", ") + "."
    : "Проверка PD, LGD и EAD по позициям. Сверка RWA стандартизированного подхода по отдельному риск-весу.";
  if (!supported || riskForm.hidden) return;
  const now = new Date();
  riskForm.elements.date.value = new Date(now.getTime() - 86400000).toISOString().slice(0, 10);
  riskForm.elements.as_of.value = now.toISOString().slice(0, 19);
}

function renderPortfolioRisk(report) {
  const checks = {
    pd_range: "Диапазон PD", lgd_range: "Диапазон LGD", ead_nonnegative: "EAD ≥ 0",
    default_pd: "PD для дефолта", rwa_nonnegative: "RWA ≥ 0",
    sa_rwa: "RWA · стандартизированный подход", expected_loss: "Сверка ожидаемых потерь",
  };
  el("portfolio-risk-title").textContent = report.mart + " · " + report.date;
  el("portfolio-risk-coverage").textContent = [
    report.as_of.replace("+00:00", " UTC"),
    "позиций в срезе " + number.format(report.positions),
    "строк с некорректным ключом " + number.format(report.invalid_key_rows),
    "строк с повторяющимися ключами " + number.format(report.duplicate_rows),
    "допуск на позицию " + report.amount_tolerance + " в валюте позиции",
  ].join(" · ");
  for (const id of ["checks", "amounts", "weighted"]) el("portfolio-risk-" + id).replaceChildren();
  for (const [id, label] of Object.entries(checks)) {
    const { passed, failed, missing, not_applicable } = report.checks[id];
    const row = appendRow("portfolio-risk-checks", [
      label, number.format(passed), number.format(failed), number.format(missing), number.format(not_applicable),
    ]);
    row.cells[2].classList.toggle("alert", failed > 0);
    row.cells[3].classList.toggle("alert", missing > 0);
  }
  for (const { currency, rwa_compare, el_compare, weighted_pd, weighted_lgd } of report.currencies) {
    for (const [label, totals] of [["RWA", rwa_compare], ["Ожидаемые потери", el_compare]]) {
      const { positions, observed, expected, net_delta, absolute_delta } = totals;
      appendRow("portfolio-risk-amounts", [
        currency, label, number.format(positions),
        ...(positions ? [observed, expected, net_delta, absolute_delta] : [null, null, null, null]),
      ]);
    }
    for (const [label, totals] of [["PD", weighted_pd], ["LGD", weighted_lgd]]) {
      appendRow("portfolio-risk-weighted", [
        currency, label, totals.value == null ? null : riskPercent.format(Number(totals.value)),
        number.format(totals.positions), totals.ead,
      ]);
    }
  }
  el("portfolio-risk-result").hidden = false;
}

const jobStatuses = {
  queued: "В очереди", running: "Проверяет витрину", succeeded: "Готово",
  failed: "Ошибка", interrupted: "Прервано", cancelled: "Отменено",
};

const jobWaitReasons = {
  worker: "Ждёт запуска",
  account: "В аккаунте уже идёт расчёт",
  source: "Координатор источника занят",
};

function elapsedJobTime(milliseconds) {
  const seconds = Math.floor(milliseconds / 1000);
  if (seconds === 0) return milliseconds ? "меньше 1 с" : "0 с";
  if (seconds < 60) return seconds + " с";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return minutes + " мин " + seconds % 60 + " с";
  return Math.floor(minutes / 60) + " ч " + minutes % 60 + " мин";
}

function updateJobTiming(jobs) {
  const hints = el("jobs-list").querySelectorAll(".job-timing");
  jobs.forEach(({ timing }, index) => {
    const parts = [];
    if (timing?.wait_reason) parts.push(jobWaitReasons[timing.wait_reason]);
    if (timing?.queue_wait_ms != null) parts.push("Ожидание " + elapsedJobTime(timing.queue_wait_ms));
    if (timing?.run_ms != null) parts.push("Расчёт " + elapsedJobTime(timing.run_ms));
    const hint = hints[index];
    const text = parts.join(" · ");
    if (hint.textContent !== text) hint.textContent = text;
    hint.hidden = !text;
  });
}

function renderJobs(jobs) {
  const next = JSON.stringify(jobs.map(({ timing, ...job }) => job));
  if (renderedJobs === next) {
    updateJobTiming(jobs);
    return;
  }
  renderedJobs = next;
  el("jobs-table").hidden = jobs.length === 0;
  const active = jobs.filter(({ status }) => ["queued", "running"].includes(status)).length;
  el("jobs-note").textContent = jobs.length === 0
    ? "Запусти фоновый анализ из отчёта витрины."
    : active ? "Активных расчётов " + active : "Можно открыть результаты завершённых расчётов.";
  el("jobs-list").replaceChildren();
  for (const job of jobs) {
    const label = { "portfolio-risk": "Контроль RWA, PD и LGD", "mart-history": "Профиль по истории",
      reconciliation: "Сверка витрин" }[job.kind] ?? job.metric;
    const row = appendRow("jobs-list", [
      job.connection_label + " · " + job.table + " · " + label,
      job.date, job.cached ? "Готово · из кэша" : jobStatuses[job.status],
      new Date(job.created_at * 1000).toLocaleString("ru"),
    ]);
    const timing = document.createElement("span");
    timing.className = "hint job-timing";
    row.cells[2].append(timing);
    if (job.error) {
      const error = document.createElement("span");
      error.className = "hint";
      error.textContent = job.error;
      row.cells[2].append(error);
    }
    const cell = row.insertCell();
    const action = job.status === "succeeded" ? "open" : job.status === "queued" ? "cancel" : job.can_retry ? "retry" : "";
    if (action) {
      const button = document.createElement("button");
      button.className = "secondary";
      button.type = "button";
      button.dataset.action = action;
      button.dataset.id = job.id;
      button.dataset.kind = job.kind ?? "";
      button.textContent = { open: "Открыть", cancel: "Отменить", retry: "Повторить" }[action];
      cell.append(button);
    }
  }
  updateJobTiming(jobs);
}

async function refreshJobs() {
  if (!signedIn) return;
  clearTimeout(jobPoll);
  const revision = ++jobRefresh;
  try {
    const jobs = await api("jobs");
    if (revision !== jobRefresh) return;
    renderJobs(jobs);
    if (jobs.some(({ status }) => ["queued", "running"].includes(status))) {
      jobPoll = setTimeout(refreshJobs, 1500);
    }
  } catch {
    if (revision !== jobRefresh) return;
    renderedJobs = "";
    el("jobs-note").textContent = "Не удалось обновить фоновые расчёты.";
  }
}

function closeRetry() {
  retryForm.reset();
  retryForm.hidden = true;
  el("retry-right-password").hidden = true;
  delete retryForm.dataset.id;
}

el("refresh-jobs").addEventListener("click", refreshJobs);
el("close-job-retry").addEventListener("click", closeRetry);

async function openJob(id) {
  const job = await api("jobs/" + id);
  if (job.status !== "succeeded") return message(job.error || jobStatuses[job.status]);
  el("job-result").hidden = true;
  el("portfolio-risk-result").hidden = true;
  el("job-history-result").hidden = job.kind !== "mart-history";
  if (job.kind === "portfolio-risk") {
    renderPortfolioRisk(job.result);
  } else if (job.kind === "mart-history") {
    el("job-history-result").append(el("history-result"));
    renderHistory(job.result);
  } else if (job.kind === "reconciliation") {
    await investigations.open("reconciliation", job.result.id);
  } else {
    renderCohort(job.result, "job");
    const parquet = el("job-parquet");
    parquet.hidden = !job.result.parquet;
    if (job.result.parquet) parquet.href = "/api/jobs/" + id + "/parquet";
    else parquet.removeAttribute("href");
  }
  message(job.cached ? "Открыт сохранённый результат из кэша." : "Результат фонового анализа открыт.");
}

el("jobs-list").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button || busy) return;
  const { action, id, kind } = button.dataset;
  if (action === "retry") {
    closeRetry();
    retryForm.dataset.id = id;
    el("job-retry-title").textContent = button.closest("tr").cells[0].textContent;
    el("retry-right-password").hidden = kind !== "reconciliation";
    retryForm.hidden = false;
    retryForm.elements.password.focus();
    return;
  }
  perform(async () => {
    if (action === "open") {
      await openJob(id);
    } else {
      await api("jobs/" + id + "/cancel", {});
      await refreshJobs();
      message("Задача отменена.");
    }
  });
});

retryForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (busy) return;
  const id = retryForm.dataset.id;
  const password = retryForm.elements.password.value;
  const right_password = retryForm.elements.right_password.value;
  closeRetry();
  perform(async () => {
    const job = await api("jobs/" + id + "/retry", { password, right_password });
    await refreshJobs();
    message(job.cached ? "Найден сохранённый результат. Открой его в разделе «Фоновые расчёты»." : "Повтор поставлен в очередь.");
  });
});

function drawHistory() {
  const canvas = el("history-chart");
  const points = dailyHistory?.daily_counts || [];
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!points.length || width < 80 || height < 80) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext("2d");
  const palette = getComputedStyle(document.documentElement);
  ctx.scale(scale, scale);

  const high = Math.max(1, ...points.map((point) => point.rows));
  const left = width < 370 ? 53 : 70;
  const right = width - 18;
  const top = 14;
  const bottom = height - 31;
  const x = (index) => left + index / (points.length - 1 || 1) * (right - left);
  const y = (rows) => bottom - rows / high * (bottom - top);
  ctx.font = "11px IBM Plex Mono, monospace";
  ctx.textBaseline = "middle";
  ctx.fillStyle = palette.getPropertyValue("--muted").trim();
  ctx.strokeStyle = palette.getPropertyValue("--chart-grid").trim();
  const levels = [...new Set([0, Math.round(high / 2), high])];
  for (const value of levels) {
    const line = y(value);
    ctx.fillText(number.format(value), 2, line, left - 6);
    ctx.beginPath();
    ctx.moveTo(left, line);
    ctx.lineTo(right, line);
    ctx.stroke();
  }
  ctx.fillText(points[0].date, left, height - 13);
  ctx.textAlign = "right";
  ctx.fillText(points.at(-1).date, right, height - 13);

  ctx.beginPath();
  points.forEach((point, index) => {
    if (index === 0) ctx.moveTo(x(index), y(point.rows));
    else ctx.lineTo(x(index), y(point.rows));
  });
  ctx.strokeStyle = palette.getPropertyValue("--accent").trim();
  ctx.lineWidth = 2;
  ctx.stroke();
  const current = points.at(-1);
  ctx.beginPath();
  ctx.arc(right, y(current.rows), 4, 0, Math.PI * 2);
  ctx.fillStyle = dailyHistory.signals[0].status === "anomaly" ? palette.getPropertyValue("--attention").trim() : palette.getPropertyValue("--accent").trim();
  ctx.fill();
  canvas.setAttribute("aria-label", "Число строк с " + points[0].date + " по " + current.date +
    ". В выбранный день " + number.format(current.rows) + " строк.");
}

function renderHistory(report) {
  dailyHistory = report;
  el("history-result-title").textContent = (report.mart ? report.mart + " · " : "") + "Срез за " + report.date;
  el("history-result-note").textContent = report.missing_target
    ? "За выбранную дату нет строк. Долю NULL и среднее за этот день вычислить нельзя."
    : "Период сравнения начинается " + report.history_start + ".";
  const descriptions = {
    anomaly: "Аномалия", ok: "В пределах истории",
    inconclusive: "Недостаточно данных", insufficient_history: "Мало истории", unavailable: "Нет данных",
  };
  const badge = el("history-badge");
  badge.textContent = descriptions[report.status];
  badge.classList.toggle("alert", report.status === "anomaly");
  el("history-signals").replaceChildren();
  for (const signal of report.signals) {
    const [metric, column] = signal.metric.split(/:(.*)/s, 2);
    const label = metric === "row_count" ? "Число строк" : (metric === "null_rate" ? "Доля NULL" : "Среднее") + " · " + column;
    const format = (value) => value === null ? null : metric === "null_rate" ? percent.format(value) : number.format(value);
    const row = appendRow("history-signals", [
      label, format(signal.observed), format(signal.baseline_median),
      signal.p_value === null ? null : number.format(signal.p_value), signal.calibration_days, descriptions[signal.status],
    ]);
    row.lastElementChild.classList.toggle("alert", signal.status === "anomaly");
  }
  el("history-result").hidden = false;
  drawHistory();
}

function renderPsk(report) {
  el("psk-panel").hidden = !report;
  if (!report) return;

  const evaluated = report.status === "evaluated";
  el("psk-results").hidden = !evaluated;
  el("psk-note").textContent = {
    missing_columns: "Для сверки добавь поля " + (report.missing_columns || []).join(", ") + ".",
    reference_required: "Настрой версию справочника лимитов ПСК.",
    reference_invalid: "Справочник недоступен или содержит некорректные периоды.",
    evaluated: (report.reference_kind === "synthetic" ? "Синтетический справочник" : "Справочник с источниками Банка России") +
      " · " + report.reference_version + ". Результаты по выборке для проверки риск-командой.",
  }[report.status];
  if (!evaluated) return;

  el("psk-counts").replaceChildren();
  const labels = {
    within_limit: "В пределах справочника", above_limit: "Выше лимита · проверить",
    suspended: "Ограничение приостановлено", uncovered: "Категория или период вне справочника",
    invalid: "Недостаточно данных договора", not_applicable: "Вне области проверки",
  };
  for (const [status, count] of Object.entries(report.counts)) {
    const row = appendRow("psk-counts", [labels[status], number.format(count)]);
    if (status === "above_limit" && count > 0) row.lastElementChild.className = "alert";
  }

  el("psk-reference-details").hidden = report.rules.length === 0;
  el("psk-rules").replaceChildren();
  for (const rule of report.rules) {
    const row = appendRow("psk-rules", [
      rule.lender + " · " + rule.category, rule.valid_from + " — " + rule.valid_until + " (граница)",
      rule.limit_percent ?? "Приостановлен", number.format(rule.rows), "",
    ]);
    if (rule.source) {
      const link = document.createElement("a");
      link.href = rule.source;
      link.textContent = "Банк России";
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      row.lastElementChild.append(link);
    } else {
      row.lastElementChild.textContent = "Синтетика";
    }
  }
}

const finance = id => el("finance-" + id);
let financePlan = null;
let financeRevision = 0;
let statementCard = null;
let statementCatalog = null;
async function updateStatementChoices() {
  const revision=financeRevision;
  const active=finance("form").value==="links";
  finance("link-label").hidden=!active;
  finance("link-card").hidden=true;
  finance("link").replaceChildren(new Option("Выбери сверку",""));
  finance("preview").disabled=active;
  statementCard=null;
  if (!active) return;
  const day=finance("day").value, org=finance("org").value;
  if (!day || !org) return;
  if (!statementCatalog) {
    try {
      const cards=await api("rules/statement-links");
      if (revision!==financeRevision) return;
      statementCatalog=cards;
    } catch {
      if (revision===financeRevision) finance("note").textContent="Не удалось загрузить список сверок.";
      return;
    }
  }
  const cards=statementOptions(statementCatalog,org,day);
  if (!cards.length) {
    finance("note").textContent="Для этого сочетания нет сверок. Нужна коммерческая организация или НКО и 31 декабря 2020–2026 года.";
    return;
  }
  for (const card of cards) finance("link").add(new Option(card.title,card.key));
}
finance("link").addEventListener("input",()=>{
  clearFinance();
  statementCard=statementOptions(statementCatalog || [],finance("org").value,finance("day").value)
    .find(card=>card.key===finance("link").value);
  finance("preview").disabled=!statementCard;
  finance("link-card").hidden=!statementCard;
  if (statementCard) {
    finance("link-code").textContent=statementCard.formula;
    finance("link-explain").textContent=statementCard.review;
  }
});
finance("example").onclick=()=>{
  if (!statementCard) return;
  try {
    const example=statementCSV(statementCard,finance("day").value);
    const url=URL.createObjectURL(new Blob([example],{type:"text/csv;charset=utf-8"}));
    const a=document.createElement("a");
    a.download="dataguard-statements.csv";
    a.href=url;
    a.click();
    setTimeout(()=>URL.revokeObjectURL(url),2000);
  } catch {
    finance("note").textContent="Не удалось подготовить пример.";
  }
};
function clearFinance(reset = false) {
  financeRevision++;
  financePlan = null;
  finance("confirm").disabled = true;
  finance("result").hidden = true;
  finance("findings").replaceChildren();
  finance("note").textContent = "";
  if (reset) {
    for (const id of ["org","form","day"]) finance(id).value = "";
    finance("editor").open = false;
    finance("editor").hidden = true;
    updateStatementChoices();
  }
  finance("hint").textContent = ({
    vat:"Конец квартала 2026 года. Для плательщика НДС. Суммы налога в целых рублях, строки 200 и 210 заполни явно, включая ноль.",
    f0503737:"Пилот по форме 0503737 за 2025 год. Сохрани знаки строк. Для одного учреждения выгрузи один вид деятельности.",
    links:"Полные годовые формы · 31 декабря 2020–2026. Нужны entity_id, date, unit и суммы со знаком в rXXXX или code и amount. Сравни итоговую графу в одном периметре. Без колонки currency суммы считаются рублёвыми. Разница в одну единицу откроет отдельный инцидент о возможном округлении.",
  })[finance("form").value] || "Годовой отчёт за 2025 или 2026 год по полной форме. Расходы и выплаты укажи со знаком минус.";
}
for (const id of ["org","form","day"]) finance(id).addEventListener("input", () => {
  clearFinance();
  updateStatementChoices();
});
finance("preview").onclick = () => perform(async () => {
  clearFinance();
  if (!activeMart || !finance("org").value || !finance("form").value || !finance("day").value) {
    finance("note").textContent = "Выбери организацию, форму и дату отчёта.";
    return;
  }
  const revision = financeRevision;
  try {
    const linked=finance("form").value==="links";
    if (linked && !statementCard) return;
    const plan = await api("rules/finance", {...activeMart,organization:finance("org").value,
      ...(linked ? {link:statementCard.key}:{}),
      form:finance("form").value,day:finance("day").value});
    if (revision !== financeRevision) return;
    finance("reference").textContent = plan.summary + " ↗";
    finance("reference").href = plan.reference;
    finance("coverage").textContent = plan.result.detail;
    finance("findings").replaceChildren(...plan.result.checks.map(item => {
      const row = document.createElement("div");
      const title = document.createElement("b");
      const state = document.createElement("span");
      title.textContent = item.formula;
      state.textContent = "Совпало " + item.passed + " · Расхождений " + item.failed + " · Нет данных " + item.unknown;
      if (linked) state.textContent = "Совпало " + item.passed + " · Возможное округление " + item.rounding
        + " · Других расхождений " + item.differences + " · Не сопоставлено " + item.unknown;
      row.dataset.attention = String(Boolean(item.failed || item.unknown));
      row.append(title, state);
      return row;
    }));
    financePlan = plan.token;
    finance("confirm").disabled = !financePlan;
    finance("result").hidden = false;
  } catch (error) {
    if (revision === financeRevision) finance("note").textContent = error.message;
  }
}, "Сверяю отчётные строки…");
finance("confirm").onclick = () => perform(async () => {
  if (!financePlan || !finance("interval").reportValidity()) return;
  const revision = financeRevision;
  finance("confirm").disabled = true;
  try {
    await api("rules/confirm", {token:financePlan, interval_seconds:Number(finance("interval").value),
      confirmed:true, boundary_ok:true});
    if (revision === financeRevision) {
      financePlan = null;
      finance("note").textContent = "Мониторинг включён. Расписание и пауза доступны в разделе «Мои правила».";
    }
    await refreshMonitorList();
  } catch (error) {
    if (revision === financeRevision) finance("note").textContent = error.message;
  }
}, "Сохраняю расписание…");

function renderReport(report) {
  clearFinance(true);
  finance("editor").hidden = selectedProfile()?.engine !== "duckdb";
  rules.open(activeMart, selectedProfile()?.engine, report.rule_columns ?? report.columns);
  el("report-title").textContent = report.mart.name;
  el("sample-explanation").textContent = [
    report.sample.limited
      ? "Достигнут лимит выборки. Результаты описывают считанные строки."
      : "В выборку вошли все строки, доступные запросу.",
    report.columns_limited ? "Показаны только первые " + report.column_limit + " колонок." : "",
  ].filter(Boolean).join(" ");
  const martStatus = report.mart.status;
  const productLabel = martStatus === "family_inferred" ? "Семейство · " + report.product.label : report.product.label;
  el("product").textContent = productLabel;
  el("product").classList.toggle("alert", martStatus === "needs_review");
  el("sample-rows").textContent = number.format(report.sample.rows);
  el("column-count").textContent = number.format(report.columns.length);
  el("columns-with-nulls").textContent = number.format(report.columns.filter((column) => column.null_count > 0).length);
  const evidence = report.product.evidence;
  const basis = evidence.length
    ? (report.product.basis === "values" ? "Признаки в значениях полей " : "Признаки в полях ") +
      evidence.join(", ") + "."
    : "В выборке недостаточно признаков продукта.";
  const review = {
    competing_signals: "Поля дают признаки нескольких семейств.",
    conflicting_values: "Поля с типом продукта противоречат друг другу.",
    conflicting_schema: "Значения и структура указывают на разные продукты.",
    unrecognised_values: "В поле продукта есть нераспознанные метки.",
    multiple_products: "В выборке есть разные продукты.",
    multiple_codes: "В выборке есть разные продуктовые коды.",
  };
  el("classification").textContent = [review[report.product.reason], basis].filter(Boolean).join(" ");
  renderTemporal(report.temporal);
  renderMartMonitor(report.monitoring, report.monitor_demo);
  renderAccounting(report.budget || report.debt || report.sales ? null : report.accounting);
  renderSales(report.sales, report.accounting);
  if (report.sales) el("checks-heading").textContent = "Проверки продаж";
  renderBudget(report.budget, report.accounting, appendRow);
  renderDebt(report.debt, report.accounting);
  if (report.budget) el("checks-heading").textContent = "Проверки бюджета";
  if (report.debt) el("checks-heading").textContent = "Проверки задолженности";
  renderRoleResolution(report.role_resolution);
  el("profiles").replaceChildren();
  for (const column of report.columns) {
    const nulls = column.null_rate === null ? "—" : number.format(column.null_count) + " · " + percent.format(column.null_rate);
    appendRow("profiles", [
      column.name, column.type, nulls, column.distinct_count, column.min, column.max, column.mean, column.median,
    ]);
  }
  renderChecks(report);
  renderPsk(report.psk);
  renderDbtLineage(report.dbt_lineage);
  el("report").hidden = false;
  preparePortfolioRisk(report);
  prepareMonthly(report);
  prepareHistory(report);
}

function renderChecks(report) {
  el("checks").replaceChildren();
  el("checks-empty").hidden = report.checks.length !== 0;
  el("checks-table").hidden = report.checks.length === 0;
  for (const check of report.checks) {
    const row = appendRow("checks", [check.label, check.columns.join(", "), check.evaluated, check.violations]);
    if (check.violations === 0) row.lastElementChild.className = "clear";
  }
}

function renderDbtLineage(lineage) {
  const statuses = {
    success: "Собрано", pass: "Пройдена", fail: "Нарушение", warn: "Предупреждение",
    error: "Ошибка", skipped: "Пропущено", "runtime error": "Ошибка выполнения",
    "partial success": "Частично выполнено", "no-op": "Без изменений", unknown: "Неизвестный статус",
  };
  el("dbt-lineage-panel").hidden = !lineage;
  const available = lineage?.status === "available";
  el("dbt-lineage-results").hidden = !available;
  const history = lineage?.history ?? [];
  renderDbtIncident(lineage?.incident, history[0]);
  renderDbtHistory(history);
  el("dbt-nodes").replaceChildren();
  el("dbt-tests").replaceChildren();
  if (!lineage) return;
  el("dbt-lineage-note").textContent = available
    ? "Загруженный запуск от " + new Date(lineage.generated_at).toLocaleString("ru") +
      (lineage.truncated ? " · показана часть зависимостей и проверок" : "")
    : "В артефакте несколько моделей с одним именем витрины.";
  if (!available) return;
  const nodes = [lineage.target, ...lineage.upstream];
  const labels = new Map(nodes.map((node) => [node.id, node.relation || node.name]));
  const parents = new Map();
  for (const [source, target] of lineage.edges) {
    if (!parents.has(target)) parents.set(target, []);
    parents.get(target).push(labels.get(source));
  }
  for (const node of nodes) {
    const state = node.result?.status;
    const row = appendRow("dbt-nodes", [
      labels.get(node.id), parents.get(node.id)?.join(", "),
      state ? statuses[state] : node.kind === "source" ? "Источник" : "Нет результата в этом запуске",
      node.result?.seconds == null ? null : number.format(node.result.seconds),
    ]);
    row.cells[2].classList.toggle("alert", ["fail", "error", "runtime error", "warn"].includes(state));
  }
  el("dbt-test-table").hidden = lineage.tests.length === 0;
  for (const test of lineage.tests) {
    const state = test.result?.status;
    const row = appendRow("dbt-tests", [
      test.name, number.format(test.depth), state ? statuses[state] : "Нет результата в этом запуске",
      test.result?.failures == null ? null : number.format(test.result.failures),
    ]);
    row.cells[2].classList.toggle("alert", ["fail", "error", "runtime error", "warn"].includes(state));
  }
}

function renderDbtIncident(incident, latest) {
  const states = {
    blocked: ["Сборка витрины остановилась", "Возможные блокирующие шаги и тесты в этом запуске."],
    failed: ["Ошибка сборки витрины", "Проверь указанный шаг в журнале выполнения dbt."],
    skipped: ["Витрина пропущена", "Для диагностики нужен журнал запуска или результаты входных шагов."],
    quality_failed: ["Есть упавшие проверки dbt", "Проверь результаты тестов в цепочке витрины."],
    not_run: ["Статус сборки витрины неизвестен", "Для этой витрины нет статуса в загруженном запуске."],
    restored: ["Восстановление подтверждено", "Витрина собрана. Шаги и тесты, которые раньше падали, прошли."],
    awaiting_checks: ["Нужна повторная проверка", "Витрина собрана. Ждём результата шага или теста из предыдущего сбоя."],
  };
  const status = incident?.status ?? latest?.status;
  el("dbt-incident").hidden = !states[status];
  const list = el("dbt-incident-findings");
  list.replaceChildren();
  if (!states[status]) return;
  const [title, note] = states[status];
  const heading = el("dbt-incident-title");
  heading.textContent = title;
  heading.classList.toggle("alert", ["blocked", "failed", "quality_failed"].includes(status));
  heading.classList.toggle("clear", status === "restored");
  el("dbt-incident-note").textContent = note;
  for (const finding of incident?.findings ?? []) {
    const item = document.createElement("li");
    const count = finding.failures == null ? "" : " · нарушений " + number.format(finding.failures);
    item.textContent = finding.name + count + " · " + finding.path.join(" → ");
    list.append(item);
  }
}

function renderDbtHistory(history) {
  const labels = {
    success: "Собрано", blocked: "Сборка остановилась", failed: "Ошибка сборки", skipped: "Пропущено",
    not_run: "Нет результата", quality_failed: "Есть упавшие проверки", restored: "Восстановлено",
    awaiting_checks: "Ожидает повторной проверки", "partial success": "Частично выполнено",
    warn: "Предупреждение", "no-op": "Без изменений",
  };
  el("dbt-history-panel").hidden = history.length === 0;
  el("dbt-history").replaceChildren();
  for (const run of history) {
    const elapsed = run.recovery_seconds;
    const row = appendRow("dbt-history", [
      new Date(run.generated_at).toLocaleString("ru"), labels[run.status] ?? "Неизвестный статус",
      run.finding, elapsed == null ? null : number.format(elapsed) + " с",
    ]);
    row.cells[1].classList.toggle("alert", ["blocked", "failed", "quality_failed"].includes(run.status));
    row.cells[1].classList.toggle("clear", run.status === "restored");
  }
}

el("auth").addEventListener("submit", (event) => {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(event.currentTarget));
  const mode = event.submitter?.value === "signup" ? "signup" : "login";
  if (mode === "login") delete values.signup_code;
  perform(async () => {
    const result = await api(mode, values);
    el("auth").reset();
    showAccount(result.username);
    await refreshConnections();
    message("");
  });
});

el("logout").addEventListener("click", () => perform(async () => {
  await api("logout", {});
  showAccount(null);
  message("");
}));

function configureEngine(resetDefaults) {
  const fields = add.elements;
  const engine = fields.engine.value;
  const file = engine === "sqlite";
  const impala = engine === "impala";
  const custom = engine === "sqlalchemy";
  el("network-address").hidden = file;
  el("network-user").hidden = file;
  fields.host.disabled = file;
  fields.port.disabled = file;
  fields.username.disabled = file;
  el("db-label").hidden = impala;
  fields.database.disabled = impala;
  el("database-title").textContent = file ? "Файл SQLite" : engine === "oracle" ? "Имя сервиса" : "База данных";
  fields.database.placeholder = file ? "bank.sqlite3" : engine === "oracle" ? "ORCLPDB1" : "bank";
  el("schema-label").hidden = file;
  fields.schema.disabled = file;
  fields.schema.required = ["postgres", "greenplum", "impala"].includes(engine);
  fields.schema.placeholder = "Схема по умолчанию";
  el("impala-auth").hidden = !impala;
  fields.auth.disabled = !impala;
  el("dialect-label").hidden = !custom;
  fields.dialect.disabled = !custom;
  fields.dialect.required = custom;
  el("dialect-note").hidden = !custom;
  el("tls-label").hidden = file || custom;
  fields.tls.disabled = file || custom;
  const note = el("sqlite-note");
  note.hidden = !file;
  note.textContent = "Имя файла в папке аккаунта var/sources/" + el("account-name").textContent + "/.";
  if (resetDefaults) {
    fields.port.value = { impala: 21050, mysql: 3306, mariadb: 3306, mssql: 1433, oracle: 1521,
      postgres: 5432, greenplum: 5432 }[engine] || "";
    fields.schema.value = impala ? "default" : engine === "mssql" ? "dbo" : fields.schema.required ? "public" : "";
  }
}

add.elements.engine.addEventListener("change", () => configureEngine(true));
add.addEventListener("submit", (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(add));
  perform(async () => {
    if (data.port !== undefined) data.port = Number(data.port);
    const created = await api("connections", { ...data, tls: add.elements.tls.checked });
    add.reset();
    configureEngine(false);
    await refreshConnections(created.id);
    message("Подключение сохранено.");
  });
});

selection.addEventListener("change", resetSelection);
tableName.addEventListener("input", () => {
  clearFinance(true);
  if (el("rule-dock").childElementCount) rules.reset();
  controlState();
});
el("inspect-dbt").addEventListener("click", () => perform(async () => {
  const result = await api("dbt/lineage", { id: Number(selection.value), table: tableName.value });
  renderDbtLineage(result);
  if (!result) message("Для этой витрины нет загруженного запуска dbt.");
  else message("");
}, "Проверяю результаты сборки dbt…"));
dbtForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (busy) return;
  const id = Number(selection.value);
  const manifest = dbtForm.elements.manifest.files[0];
  const results = dbtForm.elements.run_results.files[0];
  if (!manifest?.size || !results?.size || manifest.size + results.size > 16 * 1024 * 1024 - 1024) {
    message("Выбери два файла JSON общим размером до 16 МБ.", true);
    return;
  }
  perform(async () => {
    let payload;
    try {
      payload = { id, manifest: JSON.parse(await manifest.text()), run_results: JSON.parse(await results.text()) };
    } catch {
      throw new Error("Не удалось прочитать manifest.json и run_results.json.");
    }
    await api("dbt/import", payload);
    dbtForm.reset();
    if (activeMart?.id === id) renderDbtLineage(await api("dbt/lineage", activeMart));
    message("Запуск dbt сохранён для выбранного подключения.");
  }, "Загружаю артефакты dbt…");
});
el("remove-connection").addEventListener("click", () => {
  const sandbox = selectedProfile()?.engine === "duckdb";
  if (sandbox && !window.confirm("Удалить импортированные таблицы этой книги из песочницы?")) return;
  perform(async () => {
    await api("connections/delete", { id: Number(selection.value) });
    await refreshConnections();
    closeIncidentDetails();
    await Promise.all([refreshMonitorList(), startIncidentFeed()]);
    if (sandbox) await refreshExcelLog();
    message(sandbox ? "Импорт удалён из песочницы." : "Подключение удалено.");
  });
});

el("replace-file").addEventListener("submit", (event) => {
  event.preventDefault();
  const profile = selectedProfile();
  const input = event.currentTarget.elements.replacement;
  const file = input.files[0];
  if (!profile?.revision || busy) return;
  if (!file?.size || file.size > 8 * 1024 * 1024 || !file.name.toLowerCase().endsWith(input.accept)) {
    message("Выбери файл " + input.accept + " размером до 8 МБ.", true);
    return;
  }
  perform(async () => {
    const target = profile.id + ":" + profile.revision;
    const candidate = new File([await file.arrayBuffer()], file.name);
    const preview = await api("excel/preview", candidate, undefined, target);
    const choice = await showPreview(profile, candidate, preview);
    if (!choice) {
      message("Замена отменена. Данные не изменились.");
      return;
    }
    message("Обновляю файл…");
    try {
      const updated = choice === "repair"
        ? await api("excel/repair", candidate, undefined, target, preview.repair.token)
        : await api("excel", candidate, undefined, target);
      await refreshConnections(updated.id);
      message("Загружена версия " + updated.versions.at(-1).number + ". Активные проверки поставлены в очередь.");
    } finally {
      await refreshExcelLog();
    }
  }, "Проверяю структуру новой версии…");
});

excelForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (busy) return;
  const file = excelForm.elements.workbook.files[0];
  if (!file || !/\.(xlsx|csv|json|jsonl|ndjson|xml)$/i.test(file.name) || file.size > 8 * 1024 * 1024 || !file.size) {
    message("Выбери Excel, CSV, JSON, JSONL, NDJSON или XML размером до 8 МБ.", true);
    return;
  }
  perform(async () => {
    try {
      const imported = await api("excel", file);
      excelForm.reset();
      await refreshConnections(imported.id);
      const rowCount = imported.sheets.reduce((total, sheet) => total + sheet.rows, 0);
      message("Файл загружен · таблиц " + number.format(imported.sheets.length) + " · строк " + number.format(rowCount) + ".");
    } finally {
      await refreshExcelLog();
    }
  }, "Загружаю файл в DuckDB…");
});

el("show-tables").addEventListener("click", () => perform(async () => {
  const result = await api("tables", { id: Number(selection.value), password: sourcePassword.value });
  el("table-names").replaceChildren(...result.tables.map((name) => new Option(name, name)));
  if (result.tables.length === 1) tableName.value = result.tables[0];
  controlState();
  const info = el("table-list-info");
  info.textContent = result.limited
    ? "Загружены первые " + result.tables.length + " имён. Витрину можно указать по имени таблицы или представления."
    : "Доступные источники витрин в схеме: " + result.tables.length;
  info.hidden = false;
  message("");
}, "Ищу источники витрин…"));

el("schema-rule").addEventListener("click", () => perform(async () => {
  const selected = { id: Number(selection.value), table: tableName.value };
  clearFinance(true);
  activeMart = null;
  rules.reset();
  el("report").hidden = true;
  renderDbtLineage(null);
  await openSchema(api, rules, selected, selectedProfile().engine, sourcePassword.value);
  message("Схема получена. Данные будут проверены после подтверждения правила.");
}, "Читаю только имена и типы полей…"));

analysis.addEventListener("submit", (event) => {
  event.preventDefault();
  if (busy) return;
  el("report").hidden = true;
  renderDbtLineage(null);
  rules.reset();
  clearFinance(true);
  activeMart = null;
  perform(async () => {
    const selected = { id: Number(selection.value), table: tableName.value };
    let report;
    try {
      report = await api("profile", {
        ...selected, password: sourcePassword.value, limit: Number(analysis.elements.limit.value),
        use_model: analysis.elements.use_model.checked,
      });
    } catch (error) {
      if (dbtEngines.has(selectedProfile()?.engine)) {
        const lineage = await api("dbt/lineage", selected).catch(() => null);
        renderDbtLineage(lineage);
      }
      throw error;
    }
    activeMart = selected;
    renderReport(report);
    el("report-title").focus({ preventScroll: true });
    el("report").scrollIntoView({ block: "start" });
    message("Отчёт готов.");
  }, "Считываю схему и выборку витрины…");
});

historyForm.elements.day_column.addEventListener("change", controlState);
el("monitor-schedule").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!activeMart || busy) return;
  const interval = Number(event.currentTarget.elements.interval_seconds.value);
  perform(async () => {
    if (activeMonitoring?.interval_seconds) {
      await updateMonitorSettings(activeMart, { interval_seconds: interval, enabled: true });
      message("Расписание сохранено.");
      return;
    }
    const report = await api("profile", {
      ...activeMart, monitor: true, password: sourcePassword.value, limit: Number(analysis.elements.limit.value),
      use_model: analysis.elements.use_model.checked, interval_seconds: interval,
    });
    renderReport(report);
    await refreshMonitorList();
    message("Наблюдение записано.");
  }, "Обновляю общий мониторинг…");
});
el("pause-mart").addEventListener("click", () => {
  if (!activeMart) return;
  perform(async () => {
    await updateMonitorSettings(activeMart, { enabled: false });
    message("Плановые проверки приостановлены.");
  });
});
el("monitor-demo-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const scenario = event.currentTarget.elements.scenario.value;
  perform(async () => {
    const fixture = await api("monitor-demo", { scenario });
    await refreshConnections(fixture.id);
    tableName.value = fixture.table;
    const selected = { id: fixture.id, table: fixture.table };
    const report = await api("profile", selected);
    activeMart = selected;
    renderReport(report);
    el("mart-monitor").scrollIntoView({ block: "start" });
    message("Учебная книга готова. Укажи интервал и подключи мониторинг.");
  }, "Загружаю учебную книгу…");
});
for (const [button, stage] of [["demo-break", "fault"], ["demo-recover", "recover"]]) {
  el(button).addEventListener("click", () => {
    if (!activeMart) return;
    perform(async () => {
      await api("monitor-demo/stage", { id: activeMart.id, stage });
      el("demo-stage-note").textContent = stage === "fault"
        ? "Сбой внесён. Следующая плановая проверка откроет инцидент." : "Исправление опубликовано. Ждём повторную проверку.";
      message("");
    });
  });
}
historyForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!activeMart) return;
  const values = Object.fromEntries(new FormData(historyForm));
  perform(async () => {
    const request = {
      ...activeMart, ...values, history_days: Number(values.history_days), password: sourcePassword.value,
    };
    if (selectedProfile()?.engine !== "sqlite") {
      await submitAnalysis("jobs/mart-history", request);
      return;
    }
    const report = await api("mart-history", request);
    el("mart-history").append(el("history-result"));
    renderHistory(report);
    message("Сравнение с историей готово.");
  }, "Сравниваю витрину с историей…");
});
new ResizeObserver(drawHistory).observe(el("history-chart"));

async function submitAnalysis(path, request) {
  const { password, ...options } = request;
  const key = JSON.stringify([path, options], (field, value) => field === "password" ? undefined : value);
  if (pendingSubmission?.key !== key) pendingSubmission = { key, id: crypto.randomUUID() };
  const job = await api(path, { ...options, password, request_id: pendingSubmission.id });
  pendingSubmission = null;
  await refreshJobs();
  message(job.cached
    ? "Найден сохранённый результат. Открой его в разделе «Фоновые расчёты»."
    : "Расчёт поставлен в очередь. Результат появится в фоновых расчётах.");
}

riskForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!activeMart || busy) return;
  const { date, as_of } = riskForm.elements;
  const request = { ...activeMart, date: date.value, as_of: as_of.value + "Z", password: sourcePassword.value };
  perform(() => submitAnalysis("jobs/portfolio-risk", request), "Ставлю контроль портфеля в очередь…");
});

monthlyForm.elements.metric.addEventListener("change", controlState);
monthlyForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!activeMart || busy) return;
  const values = Object.fromEntries(new FormData(monthlyForm));
  const action = event.submitter?.id;
  const cohort = action === "compare-cohort";
  const background = action === "background-cohort";
  if (!cohort && !background && !values.client_id.trim()) {
    message("Для анализа клиента укажи его ID.", true);
    monthlyForm.elements.client_id.focus();
    return;
  }
  if (!background) {
    el("monthly-result").hidden = true;
    el("cohort-result").hidden = true;
  }
  const common = {
    ...activeMart, date: values.date, metric: values.metric, as_of: values.as_of + "Z", password: sourcePassword.value,
  };
  perform(async () => {
    if (background) {
      await submitAnalysis("jobs/monthly-cohort", { ...common, parquet: monthlyForm.elements.parquet.checked });
      return;
    }
    if (cohort) {
      renderCohort(await api("monthly-cohort", common));
    } else {
      renderMonthly(await api("monthly-reporting", {
        ...common, client_id: values.client_id, history_months: Number(values.history_months),
      }));
    }
    message("Анализ готов.");
  }, background ? "Ставлю расчёт в очередь…" : cohort ? "Сравниваю отчёты клиентов в витрине…" : "Сравниваю месячную отчётность клиента…");
});

perform(async () => {
  const session = await api("session");
  el("signup-invite").hidden = session.signup !== "invite";
  el("signup-button").hidden = session.signup === "closed";
  showAccount(session.username);
  if (session.username) await refreshConnections();
  message("");
});
