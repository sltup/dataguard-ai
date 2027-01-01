const palette = {
  healthy: ["Без сигналов", "#168455"], attention: ["Есть сигналы", "#ce5a39"],
  paused: ["На паузе", "#98a7a0"], blocked: ["Нужен доступ", "#c38820"],
};
const local = (value) => new Date(value).toLocaleString("ru", { day: "numeric", month: "short",
  hour: "2-digit", minute: "2-digit", second: "2-digit" });
const hour = (value) => new Date(value).toLocaleTimeString("ru", { hour: "2-digit", minute: "2-digit" });

export function attemptLabel(attempt) {
  if (!attempt) return "";
  const time = `Проверка по расписанию · ${local(attempt.at)} · ${attempt.duration_ms} мс`;
  return attempt.failures ? `${time}\nСбоев подряд · ${attempt.failures}\n${attempt.detail}` : time;
}

export function condition(item) {
  return item.status === "paused" ? "paused" : item.status === "needs_secret" ? "blocked"
    : item.issues.length ? "attention" : "healthy";
}

export function overviewStats(items) {
  const values = { healthy: 0, attention: 0, paused: 0, blocked: 0 };
  for (const item of items) values[condition(item)]++;
  return values;
}

export function groupHours(hours) {
  const bars = [];
  for (let i = 0; i < hours.length; i += 2) {
    const a = hours[i], b = hours[i + 1];
    const retired = (a.withdrawn || 0) + (a.amended || 0) + (b?.withdrawn || 0) + (b?.amended || 0);
    bars.push({ at: a.at, opened: a.opened + (b?.opened ?? 0), resolved: a.resolved + (b?.resolved ?? 0),
      ...(retired ? {retired} : {}) });
  }
  return bars;
}

export function incidentStatus(status) {
  return {opened:"Открыт", resolved:"Устранён", withdrawn:"Основание утратило силу",
    amended:"Изменена редакция"}[status] || "Статус уточняется";
}

const plural = new Intl.PluralRules("ru");
export function historyLabel(point) {
  const unit = { one: "строка", few: "строки", many: "строк" }[plural.select(point.rows)];
  const size = point.rows == null ? "объём неизвестен" : point.rows.toLocaleString("ru") + " " + unit;
  return local(point.at) + " · " + size + " · активных сигналов " + point.issues;
}

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function svg(tag, attributes) {
  const elem = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) elem.setAttribute(key, value);
  return elem;
}

export function tip(element, text) {
  const bubble = document.getElementById("monitor-tip");
  element.setAttribute("aria-label", text);
  if (element.tabIndex < 0) element.tabIndex = 0;
  const show = () => {
    const box = element.getBoundingClientRect();
    bubble.textContent = text;
    bubble.hidden = false;
    const x = Math.max(10, Math.min(innerWidth - bubble.offsetWidth - 10, box.left + (box.width - bubble.offsetWidth) / 2));
    bubble.style.left = x + "px";
    bubble.style.top = (box.top > bubble.offsetHeight + 16 ? box.top - bubble.offsetHeight - 8 : box.bottom + 8) + "px";
  };
  const hide = () => { bubble.hidden = true; };
  element.addEventListener("pointerenter", show);
  element.addEventListener("pointerleave", hide);
  element.addEventListener("focus", show);
  element.addEventListener("blur", hide);
  element.addEventListener("keydown", event => { if (event.key === "Escape") hide(); });
  return element;
}

export function historyStrip(item) {
  const strip = node("div", "pulse-strip");
  if (!item.history.length) {
    strip.textContent = "Ждём проверку";
    return strip;
  }
  for (const p of item.history) {
    const tick = tip(node("span", p.issues ? "has-signal" : ""), historyLabel(p));
    tick.tabIndex = -1;
    strip.append(tick);
  }
  // One keyboard stop per series. Arrow keys move between individual measurements.
  strip.lastChild.tabIndex = 0;
  strip.addEventListener("keydown", e => {
    const next = e.key === "ArrowLeft" ? e.target.previousElementSibling
      : e.key === "ArrowRight" ? e.target.nextElementSibling : null;
    if (next) {
      e.preventDefault();
      e.target.tabIndex = -1;
      next.tabIndex = 0;
      next.focus();
    }
  });
  return strip;
}

function coverage(items) {
  const stats = overviewStats(items);
  const ring = node("div", "coverage-ring");
  const graphic = svg("svg", { viewBox: "0 0 120 120", "aria-hidden": true });
  const base = { cx: 60, cy: 60, r: 50, "stroke-width": 13, fill: "none", pathLength: 100 };
  graphic.append(svg("circle", { ...base, stroke: "#eef3ef" }));
  let offset = 0;
  const legend = node("div", "coverage-legend");
  for (const [key, [title, color]] of Object.entries(palette)) {
    const count = stats[key];
    const share = items.length ? count / items.length * 100 : 0;
    const detail = items.filter(item => condition(item) === key).slice(0, 4).map(item => item.table);
    const description = title + " · " + count + (detail.length ? "\n" + detail.join(" · ") : "");
    if (share) {
      const arc = svg("circle", { ...base, stroke: color, transform: "rotate(-90 60 60)",
        "stroke-dasharray": share + " 100", "stroke-dashoffset": -offset });
      tip(arc, description).setAttribute("tabindex", "-1");
      graphic.append(arc);
      offset += share;
    }
    const row = tip(node("div", "legend-row"), description);
    const dot = node("i");
    dot.style.backgroundColor = color;
    row.append(dot, node("span", "", title), node("b", "", count));
    legend.append(row);
  }
  const total = node("div");
  total.append(node("strong", "", items.length), node("span", "", "всего"));
  ring.append(graphic, total);
  document.getElementById("monitor-coverage").replaceChildren(ring, legend);
}

function activity(hours) {
  const bars = groupHours(hours);
  const keys = ["opened", "resolved"];
  const showRetired = bars.some(b => b.retired);
  if (showRetired) keys.push("retired");
  document.getElementById("monitor-retired").parentElement.hidden = !showRetired;
  const peak = Math.max(1, ...bars.flatMap(b => keys.map(k => b[k] || 0)));
  const chart = document.getElementById("monitor-activity");
  chart.replaceChildren();
  for (const [index, bar] of bars.entries()) {
    const end = new Date(Date.parse(bar.at) + 7200000);
    const label = local(bar.at).slice(0, -3) + " – " + hour(end) + "\nОткрыто " + bar.opened + " · устранено " + bar.resolved
      + (bar.retired ? " · снято по акту или новой редакции " + bar.retired : "");
    const slot = tip(node("div", "activity-slot"), label);
    const columns = node("div", "activity-columns");
    for (const key of keys) {
      const column = node("i", key);
      column.style.height = bar[key] ? (bar[key] / peak * 100) + "%" : "2px";
      if (!bar[key]) column.classList.add("zero");
      columns.append(column);
    }
    slot.append(columns, node("span", index % 2 ? "minor" : "", hour(bar.at)));
    chart.append(slot);
  }
  for (const key of keys) {
    document.getElementById("monitor-" + key).textContent = bars.reduce((n, point) => n + (point[key] || 0), 0);
  }
}

export function renderOverview({ monitors, hours }) {
  document.getElementById("monitor-tip").hidden = true;
  document.getElementById("monitor-charts").hidden = !monitors.length && !hours.some(h => h.opened || h.resolved || h.withdrawn || h.amended);
  coverage(monitors);
  activity(hours);
}

const budgetNumber = new Intl.NumberFormat("ru-RU", {maximumFractionDigits: 8});
const kinds = {income: "Доходы", expense: "Расходы", unknown: "Без вида", result: "Доходы − расходы"};
export function budgetLine(item) {
  const state = item.status === "breach" ? (item.kind === "income" ? "Недобор доходов" : "Перерасход")
    : item.status === "unknown" ? "Без оценки" : "В пределах";
  const delta = item.variance_pct == null ? "—" : budgetNumber.format(item.variance_pct) + "%";
  return [item.department, item.item, item.month + " · " + item.currency, budgetNumber.format(item.plan),
    budgetNumber.format(item.actual), budgetNumber.format(item.variance), delta,
    budgetNumber.format(item.tolerance_pct) + "%", state];
}

export function renderBudget(budget, accounting, appendRow) {
  const el = key => document.getElementById("budget-" + key);
  el("panel").hidden = !budget;
  for (const id of ["lines", "totals", "note", "status"]) el(id).replaceChildren();
  if (!budget) return;
  const {excluded, unclassified, included, breaches, items, totals} = budget;
  const warning = breaches > 0 || excluded > 0 || unclassified > 0;
  el("status").dataset.warning = String(warning);
  el("status").textContent = breaches ? "За пределами допуска · " + breaches
    : warning || !included ? "Неполная оценка" : "Все статьи в пределах допуска";
  el("note").textContent = [
    accounting.complete ? "Проверен весь лист" : "Нужен полный лист",
    "Учтено строк " + included + " из " + accounting.rows,
    excluded ? "Исключено " + excluded + " из-за ошибок или повторов" : "",
    unclassified ? "Без оценки направления " + unclassified : "",
    accounting.currency_defaulted ? "Валюта по умолчанию RUB" : "",
    items.length < included ? "Первые 120 строк, сначала нарушения" : "",
    totals.length < budget.total_groups ? "Первые 120 итогов" : "",
  ].filter(Boolean).join(" · ");
  for (const t of [...budget.results.map(t => ({...t, kind:"result"})), ...totals]) {
    const card = node("div", "budget-summary");
    if (t.kind === "result") card.classList.add("budget-result");
    const detail = t.breaches ? " · за пределами допуска " + t.breaches : "";
    card.append(node("strong", "", [t.month, kinds[t.kind], t.currency].join(" · ")),
      node("div", "", "План " + budgetNumber.format(t.plan) + "  ·  Факт " + budgetNumber.format(t.actual)),
      node("span", "", "Отклонение " + budgetNumber.format(t.variance) + detail));
    el("totals").append(card);
  }
  el("table").hidden = !items.length;
  for (const item of items) {
    const row = appendRow("budget-lines", budgetLine(item));
    row.dataset.state = item.status;
    row.cells[1].title = kinds[item.kind];
    row.cells[1].append(node("small", "", kinds[item.kind]));
    if (item.variance_pct == null) row.cells[6].title = "План равен нулю. Процент не рассчитывается.";
  }
}

const debtLabels = ["Срок не наступил", "1–30 дней", "31–60 дней", "61–90 дней", "Более 90 дней"];
const debtKinds = {receivable: "Дебиторская", payable: "Кредиторская"};

export function debtBars(group) {
  const total = Number(group.balance);
  return group.buckets.map(amount => total > 0 ? 100 * (Number(amount) / total) : 0);
}

function debtCard(group) {
  const card = node("section", "debt-group");
  card.append(node("h3", "", debtKinds[group.kind] + " · " + group.currency));
  const format = value => budgetNumber.format(value);
  const totals = node("div", "debt-kpis");
  for (const [label, amount, css] of [["Остаток", group.balance, ""], ["Просрочено", group.overdue, "debt-overdue"]]) {
    const tile = node("div", css);
    tile.append(node("span", "", label), node("strong", "", format(amount)));
    totals.append(tile);
  }
  card.append(totals, node("p", "hint", "Открытых обязательств " + format(group.open_count)));
  const chart = node("div", "debt-chart");
  debtBars(group).forEach((width, i) => {
    const row = node("div", "debt-age");
    const bar = node("progress", "");
    bar.max = 100;
    bar.value = width;
    bar.dataset.age = String(i);
    bar.setAttribute("aria-label", debtLabels[i] + " · " + format(group.buckets[i]));
    row.title = debtLabels[i] + " · " + format(group.buckets[i]) + " " + group.currency;
    row.append(node("span", "", debtLabels[i]), bar, node("strong", "", format(group.buckets[i])));
    chart.append(row);
  });
  card.append(chart);
  if (group.counterparties.length) {
    const details = node("details", "debt-counterparties");
    details.append(node("summary", "", "Контрагенты · до 10 крупнейших по просрочке"));
    const table = node("table", "");
    const head = node("tr", "");
    for (const label of ["Контрагент", "Остаток", "Просрочено"]) head.append(node("th", "", label));
    table.append(head);
    for (const item of group.counterparties) {
      const row = node("tr", "");
      for (const label of [item.name, format(item.balance), format(item.overdue)]) row.append(node("td", "", label));
      table.append(row);
    }
    details.append(table);
    card.append(details);
  }
  return card;
}

export function renderDebt(debt, accounting) {
  const el = key => document.getElementById("debt-" + key);
  el("panel").hidden = !debt;
  const date = el("date");
  const previous = date.value;
  date.replaceChildren();
  date.onchange = null;
  el("groups").replaceChildren();
  el("date-label").hidden = !debt?.groups.length;
  if (!debt) return;
  el("note").textContent = !accounting.complete || debt.excluded
    ? "Итоги недоступны. Проверь полноту листа, реквизиты и повторы в проверках ниже."
    : "Остатки на выбранную дату. Просрочка начинается со следующего дня после срока оплаты."
      + (accounting.currency_defaulted ? " Валюта по умолчанию RUB." : "")
      + (debt.groups.length < debt.group_count ? " Показано до 120 групп последних срезов." : "");
  const options = [...new Set(debt.groups.map(group => group.date))];
  for (const value of options) {
    const option = node("option", "", value.split("-").reverse().join("."));
    option.value = value;
    date.append(option);
  }
  if (options.includes(previous)) date.value = previous;
  const draw = () => el("groups").replaceChildren(...debt.groups.filter(group => group.date === date.value).map(debtCard));
  date.onchange = draw;
  draw();
}

const salesNumber = value => budgetNumber.format(value);
export function salesChange(period) {
  function change(label, amount) {
    if (Number(amount) === 0) return label + " без изменений (0)";
    return label + (Number(amount) > 0 ? " выросла на " : " снизилась на ") +
      salesNumber(String(amount).replace(/^-/, ""));
  }
  if (period.profit_delta == null) return "Для сравнения нужны данные за предыдущий месяц.";
  return change("Выручка", period.revenue_delta) + ", " + change("валовая прибыль", period.profit_delta) + ".";
}

function salesChart(periods, current) {
  const chart = node("div", "sales-chart");
  const rows = periods.filter(p => p.currency === current.currency && p.month <= current.month).slice(0, 12);
  const max = Math.max(...rows.flatMap(p => [Math.abs(Number(p.revenue)), Math.abs(Number(p.profit))])) || 1;
  for (const p of rows.reverse()) {
    const row = node("div", "sales-row");
    row.append(node("strong", "", p.month));
    for (const [label, value] of [["Выручка", p.revenue], ["Валовая прибыль", p.profit]]) {
      const pair = node("div", "sales-value");
      const bar = node("progress", "");
      bar.max = max;
      bar.value = Math.abs(Number(value));
      if (Number(value) < 0) bar.className = "loss";
      pair.title = label + " · " + salesNumber(value) + " " + p.currency;
      bar.setAttribute("aria-label", pair.title);
      pair.append(bar, node("span", "", salesNumber(value)));
      row.append(pair);
    }
    chart.append(row);
  }
  return chart;
}

export function renderSales(sales, accounting) {
  const el = key => document.getElementById("sales-" + key);
  const select = el("period"), body = el("body");
  el("panel").hidden = !sales;
  select.replaceChildren();
  select.onchange = null;
  body.replaceChildren();
  if (!sales) return;
  select.hidden = !sales.periods.length;
  if (!sales.periods.length) {
    el("note").textContent = "Итоги скрыты. Проверь полноту листа, повторы и расчёт прибыли ниже.";
    return;
  }
  el("note").textContent = [sales.reported ? "Валовая прибыль сверена с отчётом" : "Прибыль рассчитана по выручке и себестоимости",
    accounting.currency_defaulted ? "Валюта по умолчанию RUB" : "",
    sales.period_count > sales.periods.length ? "Первые 120 сочетаний месяца и валюты" : ""].filter(Boolean).join(" · ");
  for (const p of sales.periods) select.append(node("option", "", p.month + " · " + p.currency));
  function draw() {
    const p = sales.periods[select.selectedIndex];
    const tiles = node("div", "cash-kpis");
    for (const [label, value] of [["Валовая прибыль", p.profit], ["Выручка", p.revenue], ["Себестоимость", p.cost],
                                 ["Валовая маржа", p.margin]]) {
      const tile = node("div", "");
      tile.append(node("span", "", label), node("strong", "", value == null ? "—" :
        salesNumber(value) + (label === "Валовая маржа" ? "%" : "")));
      tiles.append(tile);
    }
    const legend = node("div", "cash-legend");
    legend.append(node("span", "", "Выручка"), node("span", "", "Валовая прибыль"), node("span", "", "Длина полосы по модулю"));
    body.replaceChildren(tiles, node("p", "sales-change", salesChange(p)), legend, salesChart(sales.periods, p));
    if (p.drivers.length) {
      body.append(node("h3", "", "Изменение валовой прибыли по группам"));
      for (const d of p.drivers) {
        const row = node("div", "sales-driver");
        row.append(node("span", "", d.name), node("strong", Number(d.change) < 0 ? "loss" : "",
          (Number(d.change) > 0 ? "+" : "") + salesNumber(d.change)));
        body.append(row);
      }
    }
  }
  select.onchange = draw;
  draw();
}

export function incidentCategory(code) {
  return ({
    schema_changed: "Качество данных", empty_mart: "Качество данных",
    product_findings: "Проверка продукта",
    accounting_findings: "Бухгалтерская сверка", budget_variance: "План-факт",
    source_unavailable: "Доступность", rule_unavailable: "Доступность",
    rule_breach: "Правило пользователя",
    cbr_threshold: "Порог ЦБ РФ", cbr_review: "Сверка ЦБ РФ",
    basel_advisory: "Ориентир Basel", regulatory_quality: "Качество данных",
    report_rounding: "Возможное округление", report_difference: "Сверка отчётности",
  })[String(code).split(":")[0]] || "Мониторинг";
}
