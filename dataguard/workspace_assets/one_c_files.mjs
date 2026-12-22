import { activeClient, clientTitle, conclusion, drawCash, rubles } from "./one_c_demo.mjs";

const inputs = ["bank", "one_c", "dwh"];
const dateLabel = day => day.split("-").reverse().join(".");
const kinds = {missing:"Пропуск", duplicate:"Дубль", extra:"Лишняя операция", unposted:"Не проведён"};

export async function encodePackage(files, source = "file") {
  const keys = source === "odata" ? ["bank","dwh"] : inputs;
  if (files.length !== keys.length || files.some(file => !file?.size || file.size > 1048576)) {
    throw new Error("Выбери все необходимые файлы до 1 МиБ каждый.");
  }
  const body = source === "odata" ? {source} : {};
  for (const [i, file] of files.entries()) {
    const bytes = new Uint8Array(await file.arrayBuffer());
    let binary = "";
    for (let j = 0; j < bytes.length; j += 8192) {
      binary += String.fromCharCode(...bytes.subarray(j, j + 8192));
    }
    body[keys[i]] = btoa(binary);
  }
  return body;
}

function button(label, action) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "secondary";
  b.textContent = label;
  b.onclick = action;
  return b;
}

export function setupOneCFiles(api) {
  const el = key => document.getElementById("oc-" + key);
  const panel = el("panel");
  let clients = [], active = null, revision = 0, pending, timer;
  let chartRequest, month = "";

  function sourceMode() {
    const direct = el("odata").checked && activeClient(clients,active)?.odata_available;
    el("ledger").hidden = Boolean(direct);
    el("one_c").required = !direct;
    el("one_c").disabled = Boolean(direct);
    if (direct) el("one_c").value = "";
    el("run").textContent = direct ? "Прочитать 1С и сверить" : "Сверить три файла";
  }
  el("odata").addEventListener("change",sourceMode);

  function clearCash() {
    chartRequest?.abort();
    chartRequest = null;
    drawCash(el("overview"), null);
  }

  async function overview(item) {
    clearCash();
    if (!item?.report) return;
    const request = chartRequest = new AbortController();
    const base = "clients/" + item.id;
    try {
      const data = await api("one-c/" + base + "/overview" + (month ? "?month=" + month : ""),
                             undefined, request.signal);
      if (request.signal.aborted || item.id !== active) return;
      if (data.revision !== item.revision) return refresh();
      el("result").hidden = !data.days.some(d => d.date === item.report.date);
      drawCash(el("overview"), data, month, value => {
        month = value;
        el("result").hidden = true;
        void overview(item);
      }, day => run(base + "/days/" + day), item.report.date);
    } catch (error) {
      if (!request.signal.aborted) el("note").textContent = error.message;
    }
  }

  function wipe() {
    clearCash();
    pending?.abort();
    pending = null;
    clearTimeout(timer);
    clients = [];
    el("upload").reset();
    el("grant").reset();
    el("access").open = false;
    el("detail").hidden = el("result").hidden = el("access").hidden = true;
    for (const id of ["clients","days","meta","state","conclusion","evidence","members","note","binding"]) {
      el(id).replaceChildren();
    }
  }

  function showReport(item) {
    const {report, incident} = item;
    el("result").hidden = !report;
    if (!report) return;
    el("result").dataset.status = report.status;
    el("state").textContent = [dateLabel(report.date), "Версия " + item.report_revision,
      report.one_c_source === "odata" ? "1С по OData" : "1С из CSV",
      incident?.status === "opened" ? "Инцидент открыт" : incident ? "Исправление подтверждено" : "Сверено"].join(" · ");
    el("conclusion").textContent = conclusion(report);
    const lines = [inputs.map((key, i) => ["Выписка", "1С", "DWH"][i] + " " + rubles(report.sources[key].closing)).join("   ·   ")];
    for (const diff of report.differences) {
      lines.push([diff.edge === "bank_one_c" ? "Выписка → 1С" : "1С → DWH", kinds[diff.kind] + " №" + diff.number,
        (diff.direction === "in" ? "приход " : "расход ") + rubles(diff.amount),
        diff.expected + " → " + diff.actual + " шт."].join(" · "));
    }
    if (report.difference_count > report.differences.length) lines.push("Показаны первые 20 из " + report.difference_count);
    el("evidence").textContent = lines.join("\n");
  }

  function render() {
    const item = activeClient(clients, active);
    el("clients").replaceChildren(...clients.map(client => {
      const label = clientTitle(client) + " · " + client.code + (client.open_days.length ? " · ⚠ " + client.open_days.length : "");
      const b = button(label, () => {
        if (pending) return;
        active = client.id;
        month = "";
        el("upload").reset();
        el("grant").reset();
        el("access").open = false;
        el("note").textContent = "";
        render();
      });
      b.setAttribute("aria-pressed", String(client === item));
      return b;
    }));
    el("detail").hidden = !item;
    if (!item) {
      if (active) el("note").textContent = "Доступ к клиенту отозван. Выбери другого клиента.";
      el("new").open = !clients.length;
      return;
    }
    active = item.id;
    el("direct").hidden = !item.odata_available;
    el("probe").hidden = !item.odata_available;
    if (!item.odata_available) el("odata").checked = false;
    sourceMode();
    el("binding").hidden = item.role !== "owner";
    el("binding").textContent = item.role === "owner" ? "ID для настройки 1С · " + item.id : "";
    el("meta").textContent = [clientTitle(item), item.code, "Счёт •••• " + item.suffix].join(" · ");
    el("access").hidden = item.role !== "owner";
    el("members").replaceChildren(...(item.members ?? []).map(username =>
      button("Отозвать доступ у @" + username, () => run("members", {username, action:"remove"}))));
    el("days").replaceChildren(...(item.open_days.length ? ["Открытые дни", ...item.open_days.map(day =>
      button(dateLabel(day), () => {
        if (pending) return;
        month = day.slice(0, 7);
        void run("clients/" + item.id + "/days/" + day);
      }))] : []));
    showReport(item);
    void overview(item);
  }

  async function run(path, data) {
    if (pending || !panel.open) return;
    const controller = new AbortController();
    const {signal} = controller;
    pending = controller;
    const item = activeClient(clients, active);
    el("note").textContent = path === "import" ? "Проверяю три источника…" : "";
    try {
      if (path === "odata/check") {
        el("note").textContent = "Проверяю схему 1С…";
        await api("one-c/odata/check", {client_id:item.id}, signal);
        if (!signal.aborted) el("note").textContent = "Схема 1С подтверждена. Операции не запрашивались.";
        return;
      }
      if (path === "import") {
        if (item.odata_available && el("odata").checked) {
          el("note").textContent = "Читаю поступления и списания из 1С за день выписки…";
          data = await encodePackage([el("bank").files[0], el("dwh").files[0]], "odata");
        } else {
          data = await encodePackage(inputs.map(name => el(name).files[0]));
        }
        data.revision = item.revision;
      }
      if (signal.aborted) return;
      if (path === "import" || path === "members") data.client_id = item.id;
      const result = await api("one-c/" + path, data, signal);
      if (signal.aborted) return;
      el("note").textContent = result.repeated ? "Этот комплект уже проверен." : "";
      if (path === "clients" && !data) {
        clients = result.clients;
        revision = result.revision;
      } else {
        if (path === "clients") {
          el("create").reset();
          el("new").open = false;
        }
        if (path === "members") el("grant").reset();
        if (path === "import" || path === "clients") el("upload").reset();
        active = result.id;
        if (path === "clients" || path === "import") month = "";
        clients = [result, ...clients.filter(c => c.id !== active)];
      }
      render();
    } catch (error) {
      if (!signal.aborted) el("note").textContent = error.message;
    } finally {
      if (pending === controller) pending = null;
    }
  }

  function refresh() {
    wipe();
    if (panel.open) void run("clients");
  }

  function reset() {
    month = "";
    wipe();
    active = null;
    revision = 0;
    el("create").reset();
    el("new").open = false;
  }

  panel.addEventListener("toggle", () => panel.open ? refresh() : reset());
  el("create").addEventListener("submit", event => {
    event.preventDefault();
    void run("clients", {label:el("label").value.trim(), code:el("code").value.trim(), account:el("account").value.trim()});
  });
  el("grant").addEventListener("submit", event => {
    event.preventDefault();
    void run("members", {action:"add", username:el("username").value.trim()});
  });
  el("probe").addEventListener("click", () => void run("odata/check"));
  el("upload").addEventListener("submit", event => {
    event.preventDefault();
    void run("import");
  });
  return {
    clear() { panel.open = false; reset(); },
    changed(value) { if (panel.open && value > revision) refresh(); },
    disconnected() {
      if (!panel.open || !clients.some(c => c.role === "member")) return;
      clearTimeout(timer);
      timer = setTimeout(refresh, 2500);
    },
  };
}
