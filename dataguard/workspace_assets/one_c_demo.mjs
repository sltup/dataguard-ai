const formatter = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 2});
export const rubles = cents => cents == null ? "—" : formatter.format(cents / 100) + " ₽";
const paths = {bank_one_c: "Выписка → 1С", one_c_dwh: "1С → DWH", both: "Оба участка"};
const kinds = {missing: "Пропуск", duplicate: "Дубль", extra: "Лишняя операция", unposted: "Не проведён"};
const states = {matched: "Сверено", mismatch: "Расхождение", incomplete: "Нет данных"};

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
    for (const id of ["meta","conclusion","state","rows","diff","help","members","access-label","access-status"]) {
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
