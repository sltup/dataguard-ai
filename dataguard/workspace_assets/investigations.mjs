const el = (id) => document.getElementById(id);
const kinds = ["demo", "ml", "passport", "reconciliation", "run"];
const collections = { passport: "passports", reconciliation: "reconciliations", run: "runs" };
const supported = new Set(["postgres", "greenplum", "impala", "duckdb"]);
const marks = {
  duplicate_positions: "Дубликаты позиций", missing_partition: "Поставка опоздала", normal: "Штатный запуск",
  match: "Совпадение по сверенным полям", differences: "Есть расхождения", invalid_keys: "Нарушение зерна или формата",
  source_changed: "Источник изменился при выполнении", empty: "Оба среза пусты",
  START: "Запуск", RUNNING: "В работе", COMPLETE: "Завершён", FAIL: "Ошибка", ABORT: "Остановлен", OTHER: "Событие",
};

function node(tag, value) {
  const element = document.createElement(tag);
  if (value !== undefined) element.textContent = value;
  return element;
}

function evidenceAnchor(item, id) {
  item.id = "investigation-proof-" + id;
  return item;
}

function table(headings, values) {
  const frame = node("div");
  frame.className = "table-wrap";
  const grid = node("table");
  const header = grid.createTHead().insertRow();
  for (const heading of headings) {
    const cell = node("th", heading);
    cell.scope = "col";
    header.append(cell);
  }
  const body = grid.createTBody();
  for (const row of values) {
    const tr = body.insertRow();
    for (const value of row) tr.insertCell().textContent = value ?? "—";
  }
  frame.append(grid);
  return frame;
}

function renderDemo(report, result, inspectRun) {
  result.append(node("h3", marks[report.finding]));
  result.append(node("p", report.accepted ? "Контрольные ожидания стенда выполнены." : "Расчёт расходится с эталоном."));
  if (report.delivery) {
    const delivery = report.delivery;
    const states = { none: "Штатно", opened: "Открыт", open: "Остаётся открытым", resolved: "Устранён" };
    const money = new Intl.NumberFormat("ru", { maximumFractionDigits: 2 });
    const deadline = delivery.deadline_at.slice(0, 16).replace("T", " ");
    result.append(node("p", `Бизнес-дата ${delivery.business_date} · срок ${deadline} UTC · ожидается договоров ${delivery.expected_contracts} на ${money.format(report.expected)} ₽.`));
    const checks = table(["Этап", "Время UTC", "Договоры", report.metric, "Версия", "Инцидент", "Журнал ETL"],
      report.timeline.map((r) => [r.label, r.at.slice(11, 16), `${r.positions} из ${r.expected_positions}`,
        money.format(r.value), r.version, states[r.incident_status]]));
    [...checks.querySelectorAll("tbody tr")].forEach((row, i) => {
      const checkpoint = report.timeline[i];
      const button = node("button", "К запуску");
      button.type = "button";
      button.className = "secondary";
      button.setAttribute("aria-label", `Открыть запуск · ${checkpoint.label}`);
      button.addEventListener("click", () => inspectRun(checkpoint));
      row.insertCell().append(button);
    });
    result.append(checks);
  } else {
    result.append(table(["Этап", "UTC", report.metric], report.timeline.map((r) => [r.label, r.at, r.value])));
  }
  const facts = node("ul");
  for (const fact of report.evidence) facts.append(evidenceAnchor(node("li", fact.text), fact.id));
  result.append(facts);
}

const bankModels = {
  share_gap: "Разница долей", median_mad: "Медиана и MAD", isolation_forest: "Isolation Forest",
  shrinkage_covariance: "Ledoit–Wolf", ridge: "Ridge с нагрузкой", quantile_boosting: "Квантильный бустинг",
  logistic: "Логистическая регрессия", classification_boosting: "Градиентный бустинг",
};

function renderBankML(report, product, result) {
  const test = report.cases[product];
  const percent = new Intl.NumberFormat("ru", { style: "percent", maximumFractionDigits: 1 });
  result.append(node("h3", test.title), node("p", test.description));
  result.append(node("p", `Синтетический тест · ${test.test_period.join(" — ")} · ${test.sizes.test} дней`));
  result.append(table(["Модель", "Найдено инцидентов", "Полнота", "Ложные тревоги на здоровых днях", "Average precision"],
    Object.entries(test.models).map(([name, { test: metrics }]) => [
      bankModels[name] + (name === test.baseline ? " · базовая" : ""),
      `${metrics.detected} из ${metrics.incidents}`, percent.format(metrics.recall),
      `${metrics.false_alarms} из ${metrics.healthy} (${percent.format(metrics.false_alarm_rate)})`,
      percent.format(metrics.average_precision),
    ])));
  const gate = `Критерий пилота: до ${percent.format(report.false_alarm_budget)} ложных тревог и прирост полноты от ${Math.round(report.min_recall_gain * 100)} п. п.`;
  result.append(node("p", gate));
  result.append(node("p", test.candidate ? "Кандидат для проверки на истории витрины — " + bankModels[test.candidate]
    : "Порог допуска не пройден. Базовый метод остаётся точкой сравнения."));
}

function renderPassport(report, result) {
  const snapshot = report.snapshot.report;
  result.append(node("h3", report.source.label + " · " + report.source.table));
  result.append(evidenceAnchor(node("p", `Срез ${report.date} · данные на ${report.as_of} · позиций ${snapshot.positions}`), "snapshot"));
  result.append(node("code", "SHA-256 " + report.snapshot.input_sha256));
  if (snapshot.currencies.length) result.append(table(
    ["Валюта", "RWA в витрине", "RWA по сверке", "Абсолютное расхождение"],
    snapshot.currencies.map((row) => [row.currency, row.rwa_compare.observed, row.rwa_compare.expected,
      row.rwa_compare.absolute_delta]),
  ));
  result.append(evidenceAnchor(table(
    ["Проверка", "Прошло", "Нарушений", "Неполные данные"],
    Object.entries(snapshot.checks).map(([name, row]) => [name, row.passed, row.failed, row.missing]),
  ), "checks"));
  if (report.dbt) {
    result.append(evidenceAnchor(node("p", `Сборка dbt ${report.dbt.invocation_id} · ${report.dbt.generated_at}`), "dbt"));
    if (report.dbt.tests.length) result.append(table(
      ["Проверка dbt", "Результат"], report.dbt.tests.map((test) => [test.name, test.result?.status]),
    ));
  }
  if (report.lineage_runs.length) result.append(table(
    ["Задача с указанным выходом", "Событие (UTC)"],
    report.lineage_runs.map((run) => [run.job, run.event_at]),
  ));
}

function renderComparison(report, result) {
  result.append(evidenceAnchor(node("h3", marks[report.status]), "buckets"));
  result.append(evidenceAnchor(node("p", `Строк A / B — ${report.source_rows.join(" / ")}. Некорректных ${report.invalid_rows.join(" / ")}. `
    + `Расходящихся групп — ${report.mismatched_buckets}. Строк прочитано для детализации — ${report.detail_rows_read}.`), "rows"));
  if (report.totals.length) result.append(table(
    ["Валюта", "Сумма A", "Сумма B"], report.totals.map((r) => [r.currency, r.left, r.right]),
  ));
  if (report.differences.length) result.append(table(
    ["Валюта", "Ключ", "Значения A", "Значения B"],
    report.differences.map((r) => [r.currency, r.key, r.left.join(", "), r.right.join(", ")]),
  ));
  if (report.detail_limited) result.append(node("p", "Детализация ограничена. Для полного просмотра сузь витрины по сегменту."));
}

function renderRun(report, result) {
  result.append(node("h3", `${report.job} · ${marks[report.status]}`));
  result.append(node("p", [
    report.namespace, report.run_id,
    report.attempt == null ? null : "попытка " + report.attempt,
    report.duration_seconds == null ? null : `${report.duration_seconds} с`,
  ].filter(Boolean).join(" · ")));
  if (report.parent) result.append(node("p", "Родительский запуск · " + report.parent));
  for (const label of ["inputs", "outputs"]) {
    if (report[label].length) result.append(table(
      [label === "inputs" ? "Вход" : "Выход", "Namespace"], report[label].map((r) => [r.name, r.namespace]),
    ));
  }
  const steps = table(["Событие", "Время источника", "Время приёма"], report.events.map(
    (event) => [marks[event.status], event.event_at, event.observed_at],
  ));
  [...steps.querySelectorAll("tbody tr")].forEach((row, i) => evidenceAnchor(row, report.events[i].evidence_id));
  result.append(steps);
}

export function setupInvestigations({ api, perform, message, submitAnalysis }) {
  const selector = el("investigation-tool");
  const records = el("investigation-record");
  const result = el("investigation-result");
  const verify = el("verify-passport");
  const compare = el("compare-passports");
  const agent = el("ask-investigation");
  const answer = el("investigation-answer");
  const history = el("investigation-history");
  let opened = null;
  let passport = null;
  let passports = [];
  let revision = 0;
  const endpoint = (kind) => "investigations/" + collections[kind];

  function clearResult() {
    revision += 1;
    opened = null;
    passport = null;
    result.replaceChildren();
    result.hidden = true;
    verify.reset();
    verify.hidden = true;
    compare.hidden = true;
    el("compare-passport-result").replaceChildren();
    el("verify-passport-result").textContent = "";
    agent.reset();
    agent.hidden = true;
    answer.replaceChildren();
  }

  function show(kind, data) {
    clearResult();
    const render = { passport: renderPassport, reconciliation: renderComparison, run: renderRun };
    if (kind === "demo") {
      renderDemo(data, result, (checkpoint) => perform(async () => {
        const events = data.lineage.filter((event) => event.run.runId === checkpoint.run_id);
        await api("investigations/events", { events });
        await open("run", checkpoint.run_ref);
      }, "Открываю запуск по контрольной точке…"));
    } else {
      render[kind](data, result);
    }
    opened = { kind, id: data.id };
    result.hidden = false;
    agent.hidden = false;
    verify.hidden = kind !== "passport";
    if (kind === "passport") {
      passport = data;
      offerComparison();
    }
    if (kind === "demo") {
      const publish = node("button", "Добавить события в журнал Airflow");
      publish.type = "button";
      publish.className = "secondary";
      publish.addEventListener("click", () => perform(async () => {
        const receipt = await api("investigations/events", { events: data.lineage });
        message(`Добавлено синтетических событий — ${receipt.accepted}.`);
      }));
      result.append(publish);
    }
  }

  function offerComparison() {
    if (!passport) return;
    const candidates = passports.filter((row) => row.id !== passport.id && row.date === passport.date
      && row.source.identity === passport.source.identity && row.source.table === passport.source.table);
    el("compare-passport-to").replaceChildren(...candidates.map((row) => new Option(row.as_of, row.id)));
    compare.hidden = candidates.length === 0;
  }

  async function loadHistory(kind, preferred) {
    if (kind === "demo" || kind === "ml") {
      history.hidden = true;
      return;
    }
    const token = revision;
    const data = await api(endpoint(kind));
    if (token !== revision || selector.value !== kind) return;
    if (kind === "passport") {
      passports = data;
      offerComparison();
    }
    const labels = { passport: "Сохранённые паспорта", reconciliation: "Сохранённые сверки", run: "Запуски задач" };
    el("investigation-history-label").textContent = labels[kind];
    records.replaceChildren(...data.map((row) => {
      const label = kind === "run" ? `${row.job} · ${marks[row.status]} · ${row.event_at}`
        : `${row.source?.table ?? row.sources.map((s) => s.table).join(" / ")} · ${row.date} · ${row.as_of}`;
      return new Option(label, row.id);
    }));
    history.hidden = data.length === 0;
    if (preferred) records.value = preferred;
  }

  selector.addEventListener("change", () => {
    clearResult();
    history.hidden = true;
    for (const kind of kinds) el("investigation-" + kind).hidden = selector.value !== kind;
    const kind = selector.value;
    perform(async () => { await loadHistory(kind); message(""); });
  });

  function submit(id, task, pending) {
    const form = el(id);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const data = Object.fromEntries(new FormData(form));
      for (const input of form.querySelectorAll('input[type="password"]')) input.value = "";
      const token = revision;
      perform(async () => {
        await task(data, token);
      }, pending);
    });
  }

  submit("run-incident", async ({ scenario }, token) => {
    const report = await api("investigations/demo/" + scenario);
    if (token === revision) show("demo", report);
    message("");
  }, "Воспроизводим инцидент…");

  submit("open-bank-ml", async ({ product }, token) => {
    const report = await api("investigations/bank-ml");
    if (token !== revision) return;
    clearResult();
    renderBankML(report, product, result);
    result.hidden = false;
    result.focus();
    message("");
  }, "Загружаю сравнение моделей…");

  submit("capture-passport", async (values, token) => {
    const report = await api(endpoint("passport"), { ...values, id: Number(values.id), as_of: values.as_of + "Z" });
    if (token !== revision) return;
    show("passport", report);
    await loadHistory("passport", report.id);
    message("Паспорт закрытия сохранён.");
  }, "Фиксируем срез и результаты сверок…");

  submit("reconcile-marts", async (values) => {
    const side = (name) => ({
      id: Number(values[name + "_id"]), table: values[name + "_table"],
      key: values[name + "_key"], currency: values[name + "_currency"],
      amount: values[name + "_amount"], password: values[name + "_password"],
    });
    await submitAnalysis(endpoint("reconciliation") + "/jobs", {
      date: values.date, as_of: values.as_of + "Z", left: side("left"), right: side("right"),
    });
  }, "Ставлю сверку витрин в очередь…");

  submit("import-lineage-events", async ({ file }) => {
    if (!file.size || file.size > 500 * 1024) throw new Error("Выбери файл OpenLineage размером до 500 КБ.");
    const text = (await file.text()).trim();
    let parsed;
    try { parsed = JSON.parse(text); }
    catch { parsed = text.split(/\r?\n/).filter((line) => line.trim()).map((line) => JSON.parse(line)); }
    const events = parsed?.events ?? (Array.isArray(parsed) ? parsed : [parsed]);
    const response = await api("investigations/events", { events });
    el("import-lineage-events").reset();
    await loadHistory("run");
    message(`Импортировано событий — ${response.accepted}.`);
  }, "Импортируем журнал…");

  el("refresh-lineage-runs").addEventListener("click", () => perform(async () => {
    await loadHistory("run");
    message(history.hidden ? "Пока нет событий запуска." : "");
  }));
  el("open-investigation").addEventListener("click", () => perform(async () => {
    const kind = selector.value;
    const token = revision;
    const report = await api(endpoint(kind) + "/" + records.value);
    if (token === revision) show(kind, report);
    message("");
  }));

  submit("verify-passport", async ({ password }, token) => {
    const check = await api(endpoint("passport") + "/" + opened.id + "/verify", { password });
    if (token !== revision) return;
    el("verify-passport-result").textContent = check.status === "reproduced"
      ? "Срез и контрольные метрики воспроизведены." : "Повторный расчёт отличается от закреплённого паспорта.";
    message("");
  }, "Пересчитываем сохранённый срез…");

  submit("compare-passports", async (values, token) => {
    const other = await api(endpoint("passport") + "/" + values.passport);
    if (token !== revision) return;
    const side = (report) => new Map(report.snapshot.report.currencies.map((row) => [row.currency, row]));
    const left = side(passport);
    const right = side(other);
    const currencies = [...new Set([...left.keys(), ...right.keys()])].sort();
    el("compare-passport-result").replaceChildren(table(
      ["Валюта", "RWA · " + passport.as_of, "RWA · " + other.as_of],
      currencies.map((ccy) => [ccy, left.get(ccy)?.rwa_compare.observed, right.get(ccy)?.rwa_compare.observed]),
    ));
    message("");
  });

  submit("ask-investigation", async ({ question }, token) => {
    const data = await api("investigations/ask", { ...opened, question });
    if (token !== revision) return;
    const list = node("ul");
    for (const fact of data.evidence) {
      const item = node("li");
      const link = node("a", fact.text);
      link.href = "#investigation-proof-" + fact.id;
      item.append(link);
      list.append(item);
    }
    const heading = data.decision === "unknown" ? "Не знаю. Недостаточно фактов для ответа."
      : data.mode === "ollama" ? "Факты, выбранные агентом" : "Найденные факты";
    answer.replaceChildren(node("p", heading),
      list, node("p", data.next_step));
    if (data.action === "review_versions" && opened.kind === "passport") {
      const link = node("a", "Открыть повторную проверку среза");
      link.href = "#verify-passport";
      answer.append(link);
    }
    message("");
  }, "Сопоставляем вопрос с доказательствами…");

  async function open(kind, id) {
    selector.value = kind;
    for (const type of kinds) el("investigation-" + type).hidden = kind !== type;
    show(kind, await api(endpoint(kind) + "/" + id));
    await loadHistory(kind, id);
    result.focus();
    message("");
  }

  return {
    open,
    sources(profiles) {
      const options = profiles.filter((profile) => supported.has(profile.engine));
      for (const input of document.querySelectorAll("[data-investigation-source]")) {
        const selected = input.value;
        input.replaceChildren(...options.map((profile) => new Option(profile.label, profile.id)));
        if (input.querySelector(`option[value="${selected}"]`)) input.value = selected;
      }
    },
    reset() {
      clearResult();
      passports = [];
      selector.value = "demo";
      for (const kind of kinds) el("investigation-" + kind).hidden = kind !== "demo";
      for (const form of el("investigations").querySelectorAll("form")) form.reset();
      records.replaceChildren();
      history.hidden = true;
      this.sources([]);
    },
  };
}
