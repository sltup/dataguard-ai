const palette = {
  healthy: ["Без сигналов", "#168455"], attention: ["Есть сигналы", "#ce5a39"],
  paused: ["На паузе", "#98a7a0"], blocked: ["Нужен доступ", "#c38820"],
};
const local = (value) => new Date(value).toLocaleString("ru", { day: "numeric", month: "short",
  hour: "2-digit", minute: "2-digit", second: "2-digit" });
const hour = (value) => new Date(value).toLocaleTimeString("ru", { hour: "2-digit", minute: "2-digit" });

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
    bars.push({ at: a.at, opened: a.opened + (b?.opened ?? 0), resolved: a.resolved + (b?.resolved ?? 0) });
  }
  return bars;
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
  const peak = Math.max(1, ...bars.flatMap(b => [b.opened, b.resolved]));
  const chart = document.getElementById("monitor-activity");
  chart.replaceChildren();
  for (const [index, bar] of bars.entries()) {
    const end = new Date(Date.parse(bar.at) + 7200000);
    const label = local(bar.at).slice(0, -3) + " – " + hour(end) + "\nОткрыто " + bar.opened + " · устранено " + bar.resolved;
    const slot = tip(node("div", "activity-slot"), label);
    const columns = node("div", "activity-columns");
    for (const key of ["opened", "resolved"]) {
      const column = node("i", key);
      column.style.height = bar[key] ? (bar[key] / peak * 100) + "%" : "2px";
      if (!bar[key]) column.classList.add("zero");
      columns.append(column);
    }
    slot.append(columns, node("span", index % 2 ? "minor" : "", hour(bar.at)));
    chart.append(slot);
  }
  for (const key of ["opened", "resolved"]) {
    document.getElementById("monitor-" + key).textContent = hours.reduce((n, point) => n + point[key], 0);
  }
}

export function renderOverview({ monitors, hours }) {
  document.getElementById("monitor-tip").hidden = true;
  document.getElementById("monitor-charts").hidden = !monitors.length && !hours.some(h => h.opened || h.resolved);
  coverage(monitors);
  activity(hours);
}
