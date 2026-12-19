const formatter = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 2});
export const rubles = cents => cents == null ? "—" : formatter.format(cents / 100) + " ₽";
const paths = {bank_one_c: "Банк → 1С", one_c_dwh: "1С → DWH", both: "Оба участка"};
const kinds = {missing: "Пропуск", duplicate: "Дубль", extra: "Лишняя операция", unposted: "Не проведён"};
const states = {matched: "Сверено", mismatch: "Расхождение", incomplete: "Нет данных"};

export function conclusion(report) {
  if (report.status === "incomplete") return "Выписка неполна. Сверка приостановлена";
  if (report.status === "matched") return "Все операции и обороты совпадают";
  if (!report.delta) return "Итоги совпадают, но операции различаются";
  return paths[report.break_at] + " · остаток DWH " + (report.delta > 0 ? "завышен" : "занижен")
    + " на " + rubles(Math.abs(report.delta));
}

export function setupOneC(api) {
  const el = key => document.getElementById("onec-" + key);
  const panel = document.getElementById("onec");
  const select = el("case");
  let clients = [], active = 0, version = 0, pending = null;

  function render() {
    const {report, incident, revision} = clients[active];
    el("clients").replaceChildren(...clients.map((client, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary";
      button.setAttribute("aria-pressed", String(index === active));
      button.textContent = client.label + " · " + states[client.report.status];
      button.onclick = () => { active = index; render(); };
      return button;
    }));
    el("switch").hidden = active !== 0;
    select.value = report.case === "offset_fixed" ? "clean" : report.case;
    el("meta").textContent = [clients[active].label, report.account, report.date.split("-").reverse().join("."),
      "Версия " + revision].join("  ·  ");
    el("result").dataset.status = report.status;
    el("conclusion").textContent = conclusion(report);
    const state = incident?.status === "resolved" ? "Исправление подтверждено" : incident
      ? "Учебный инцидент открыт" : "Контрольная поставка";
    el("state").textContent = state + (report.opening != null ? " · на начало дня " + rubles(report.opening) : "");
    el("rows").replaceChildren();
    el("totals").hidden = report.status === "incomplete";
    for (const [source, title] of [["bank","Банк"], ["one_c","1С"], ["dwh","DWH"]]) {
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
    el("help").textContent = active === 1 ? "У контрольного клиента те же номера документов и другие суммы."
      : report.detail || (report.status === "matched" ? "Сверены состав и число повторений каждой операции."
        : "Выбери «Полная поставка», чтобы проверить исправление. Обрыв выписки не закрывает инцидент.");
    el("view").hidden = false;
  }

  async function load(start) {
    if (pending) return;
    const generation = version;
    pending = new AbortController();
    select.disabled = true;
    el("note").textContent = "Сверяю три источника…";
    try {
      const data = await api(start ? "one-c/demo/start" : "one-c/demo/check",
        start ? {} : {client_id: clients[0].id, case: select.value}, pending.signal);
      if (generation !== version) return;
      if (start) {
        clients = data.clients;
        select.replaceChildren(...Object.entries(data.scenarios).map(([id, label]) => new Option(label, id)));
      } else clients[0] = data;
      el("note").textContent = "";
      render();
    } catch (error) {
      if (generation !== version) return;
      el("view").hidden = true;
      el("note").textContent = error.message + " Закрой и открой демонстрацию ещё раз.";
    } finally {
      if (generation === version) {
        pending = null;
        select.disabled = false;
      }
    }
  }

  panel.addEventListener("toggle", () => { if (panel.open) void load(true); });
  select.addEventListener("change", () => { if (active === 0) void load(false); });
  return { clear() {
    version++;
    pending?.abort();
    pending = null;
    clients = [];
    active = 0;
    panel.open = false;
    el("view").hidden = true;
    for (const id of ["clients","case","meta","conclusion","state","rows","diff","help","note"]) el(id).replaceChildren();
  }};
}
