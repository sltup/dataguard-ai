const formatter = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 2});
export const rubles = cents => cents == null ? "—" : formatter.format(cents / 100) + " ₽";
const paths = {bank_one_c: "Выписка → 1С", one_c_dwh: "1С → DWH", both: "Оба участка"};
const kinds = {missing: "Пропуск", duplicate: "Дубль", extra: "Лишняя операция", unposted: "Не проведён"};
const states = {matched: "Сверено", mismatch: "Расхождение", incomplete: "Нет данных"};

export function cashBars(days) {
  const max = Math.max(1, ...days.flatMap(d => [d.incoming, d.outgoing]));
  return days.map(d => [100 * (d.incoming / max), 100 * (d.outgoing / max)]);
}

function node(tag, label, cls) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (label != null) n.textContent = label;
  return n;
}

export function drawCash(root, data, month, changeMonth, selectDay, selected) {
  root.replaceChildren();
  root.hidden = !data?.days.length;
  if (root.hidden) return;
  const {days, summary: s} = data;
  const date = value => value.split("-").reverse().join(".");
  const head = node("div", null, "cash-heading");
  head.append(node("h3", "Движение денег · 1С"));
  if (changeMonth) {
    const filter = node("select");
    filter.setAttribute("aria-label", "Период движения денег");
    for (const value of ["", ...data.months]) {
      const option = node("option", value ? date(value) : "До 31 последнего дня с данными");
      option.value = value;
      filter.append(option);
    }
    filter.value = month;
    filter.onchange = () => changeMonth(filter.value);
    head.append(filter);
  }
  const totals = node("div", null, "cash-kpis");
  for (const [label, amount] of [["Чистый поток", s.net], ["Поступления", s.incoming],
                                 ["Выплаты", s.outgoing], ["Конечный остаток", s.closing]]) {
    const card = node("div");
    card.append(node("span", label), node("strong", rubles(amount)));
    totals.append(card);
  }
  const range = days.length === 1 ? date(days[0].date) : date(days[0].date) + " — " + date(days.at(-1).date);
  const detail = node("p", range + " · Дней с данными " + days.length + " · Проведено операций " + s.count +
    " · Расхождений " + s.differences + " · Дней с инцидентами " + s.unresolved, "cash-description");
  const chart = node("div", null, "cash-chart");
  const scale = cashBars(days);
  const legend = node("div", null, "cash-legend");
  legend.append(node("span","Поступления"), node("span","Выплаты"), node("span","Остаток на конец дня"));
  days.forEach((day, i) => {
    const row = node(selectDay ? "button" : "div", null, "cash-day");
    const warning = day.unresolved ? " · Есть расхождения" : "";
    row.title = date(day.date) + warning + " · Поступления " + rubles(day.incoming) +
      " · Выплаты " + rubles(day.outgoing) + " · Операций " + day.count + " · Остаток " + rubles(day.closing);
    if (selectDay) {
      row.type = "button";
      row.setAttribute("aria-label", "Сверка за " + row.title);
      row.setAttribute("aria-current", String(selected === day.date));
      row.onclick = () => selectDay(day.date);
    }
    const bars = node("div", null, "cash-pair");
    for (const width of scale[i]) {
      const bar = node("progress");
      bar.max = 100;
      bar.value = width;
      bar.setAttribute("aria-hidden", "true");
      bars.append(bar);
    }
    const label = node("span", date(day.date) + (day.unresolved ? " ⚠" : ""));
    if (day.unresolved) label.className = "cash-warning";
    row.append(label, bars, node("strong", rubles(day.closing)));
    chart.prepend(row);
  });
  root.append(head, totals, detail, legend, chart);
  if (selectDay) root.append(node("p", "Выбери день для сверки трёх источников. Пропущенные даты не учитываются.", "hint"));
}

export function conclusion(report) {
  if (report.status === "incomplete") return "Выписка неполна. Сверка приостановлена";
  if (report.status === "matched") return "Все операции и обороты совпадают";
  if (!report.delta) return "Итоги совпадают, но операции различаются";
  return paths[report.break_at] + " · остаток DWH " + (report.delta > 0 ? "завышен" : "занижен")
    + " на " + rubles(Math.abs(report.delta));
}

export function activeClient(clients, key) {
  return key == null ? clients[0] : clients.find(item => item.id === key) ?? null;
}

export function clientTitle(client) {
  return client.role === "owner" ? client.label : client.label + " · @" + client.owner;
}

export function setupOneC(api) {
  const el = key => document.getElementById("onec-" + key);
  const panel = document.getElementById("onec");
  const select = el("case");
  let clients = [], active = null, version = 0, pending = null, revision = 0, offlineTimer;

  function clearDetail() {
    el("detail").hidden = el("switch").hidden = el("repeat").hidden = true;
    el("access").open = false;
    el("grant").reset();
    for (const id of ["overview","meta","conclusion","state","rows","diff","help","members","access-label","access-status"]) {
      el(id).replaceChildren();
    }
  }

  function renderAccess(client) {
    el("access").hidden = client.role !== "owner";
    el("members").replaceChildren();
    if (client.role !== "owner") return;
    el("access-label").textContent = "Сотрудники · " + client.label + " · " + client.members.length;
    for (const username of client.members) {
      const row = document.createElement("li");
      const revoke = document.createElement("button");
      revoke.type = "button";
      revoke.className = "secondary quiet";
      revoke.textContent = "Отозвать";
      revoke.setAttribute("aria-label", "Отозвать доступ у " + username);
      revoke.onclick = () => void run("members", { username, action: "remove" });
      row.append("@" + username, revoke);
      el("members").append(row);
    }
  }

  function render() {
    const client = activeClient(clients, active);
    el("clients").replaceChildren(...clients.map(item => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary";
      button.setAttribute("aria-pressed", String(item === client));
      button.textContent = clientTitle(item) + " · " + states[item.report.status];
      button.onclick = () => {
        if (pending) return;
        clearDetail();
        active = item.id;
        el("note").textContent = "";
        render();
      };
      return button;
    }));
    el("view").hidden = false;
    if (!client) {
      clearDetail();
      el("note").textContent = "Доступ к выбранному клиенту отозван. Выбери другого клиента.";
      return;
    }
    active = client.id;
    const {report, incident, revision} = client;
    const cash = report.sources.one_c;
    const day = {...cash, date:report.date, unresolved:report.status === "mismatch"};
    drawCash(el("overview"), cash && report.status !== "incomplete" ? {
      days:[day], summary:{...cash, net:cash.incoming - cash.outgoing,
        differences:report.differences.length, unresolved:Number(day.unresolved)}
    } : null);
    el("detail").hidden = false;
    el("switch").hidden = !client.can_change_case;
    el("repeat").hidden = false;
    renderAccess(client);
    select.value = report.case === "offset_fixed" ? "clean" : report.case;
    el("meta").textContent = [clientTitle(client), report.account, report.date.split("-").reverse().join("."),
      "Версия " + revision].join("  ·  ");
    el("result").dataset.status = report.status;
    el("conclusion").textContent = conclusion(report);
    const state = incident?.status === "resolved" ? "Исправление подтверждено" : incident
      ? "Учебный инцидент открыт" : "Контрольная поставка";
    el("state").textContent = state + (report.opening != null ? " · на начало дня " + rubles(report.opening) : "");
    el("rows").replaceChildren();
    el("totals").hidden = report.status === "incomplete";
    for (const [source, title] of [["bank","Выписка"], ["one_c","1С"], ["dwh","DWH"]]) {
      const values = report.sources[source];
      if (!values) continue;
      const row = el("rows").insertRow();
      for (const value of [title, values.count, rubles(values.incoming), rubles(values.outgoing), rubles(values.closing)]) {
        row.insertCell().textContent = value;
      }
    }
    el("diff").replaceChildren(...report.differences.map(item => {
      const row = document.createElement("li");
      const label = document.createElement("strong");
      label.textContent = kinds[item.kind] + " · №" + item.number;
      row.append(label, " · " + (item.direction === "in" ? "приход " : "расход ") + rubles(item.amount)
        + " · " + paths[item.edge] + " · записей " + item.expected + " → " + item.actual);
      return row;
    }));
    el("help").textContent = !client.can_change_case ? "У контрольного клиента те же номера документов и другие суммы."
      : report.detail || (report.status === "matched" ? "Сверены состав и число повторений каждой операции."
        : "Выбери «Полная поставка», чтобы проверить исправление. Обрыв выписки не закрывает инцидент.");
  }

  function reset() {
    version++;
    pending?.abort();
    pending = null;
    clients = [];
    active = null;
    revision = 0;
    clearTimeout(offlineTimer);
    clearDetail();
    el("view").hidden = true;
    for (const id of ["clients","case","note"]) el(id).replaceChildren();
  }

  async function run(action, fields = {}) {
    if (pending || !panel.open) return;
    const generation = version;
    const start = action === "start";
    const key = active;
    pending = new AbortController();
    select.disabled = el("repeat").disabled = true;
    el("grant").querySelector("button").disabled = true;
    el("note").textContent = start ? "Получаю результаты…" : "";
    try {
      const data = await api("one-c/demo/" + action, start ? {} : {client_id: key, ...fields}, pending.signal);
      if (generation !== version) return;
      if (start) {
        clients = data.clients;
        revision = data.revision;
        select.replaceChildren(...Object.entries(data.scenarios).map(([id, label]) => new Option(label, id)));
      } else {
        clients = clients.map(item => item.id === key ? data : item);
        if (action === "members") {
          el("grant").reset();
          el("access-status").textContent = fields.action === "add" ? "Доступ предоставлен." : "Доступ отозван.";
        }
      }
      el("note").textContent = action === "check" ? "Сверка выполнена." : "";
      render();
    } catch (error) {
      if (generation !== version) return;
      if (action === "members") {
        el("access-status").textContent = error.message;
      } else {
        reset();
        el("note").textContent = error.message + " Закрой и открой демонстрацию ещё раз.";
      }
    } finally {
      if (generation === version) {
        pending = null;
        select.disabled = el("repeat").disabled = false;
        el("grant").querySelector("button").disabled = false;
      }
    }
  }

  function refresh() {
    if (!panel.open) return;
    const selected = active;
    const editing = el("access").open;
    const typed = el("username").value;
    reset();
    active = selected;
    if (editing) {
      el("access").open = true;
      el("username").value = typed;
    }
    void run("start");
  }

  panel.addEventListener("toggle", () => { if (panel.open) void run("start"); else reset(); });
  select.addEventListener("change", () => {
    if (activeClient(clients, active)?.can_change_case) void run("check", {case: select.value});
  });
  el("repeat").addEventListener("click", () => {
    if (activeClient(clients, active)) void run("check", {case: select.value});
  });
  el("grant").addEventListener("submit", event => {
    event.preventDefault();
    if (activeClient(clients, active)?.role === "owner") {
      void run("members", {username: el("username").value.trim(), action: "add"});
    }
  });
  return {
    clear() { panel.open = false; reset(); },
    changed(value) {
      clearTimeout(offlineTimer);
      if (value > revision) refresh();
    },
    disconnected() {
      if (!panel.open || !clients.some(c => c.role === "member")) return;
      clearTimeout(offlineTimer);
      offlineTimer = setTimeout(refresh, 2500);
    },
  };
}
