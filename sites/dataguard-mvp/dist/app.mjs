import { inferRisk, runScenario } from "./models.mjs";

const el = (id) => document.getElementById(id);
const setText = (id, value) => { el(id).textContent = value; };
const integer = new Intl.NumberFormat("ru", { maximumFractionDigits: 0 });
const percent = new Intl.NumberFormat("ru", { style: "percent", maximumFractionDigits: 1 });
const decimal = new Intl.NumberFormat("ru", { maximumFractionDigits: 3 });
const names = { row_count: "Число строк", null_rate: "Доля NULL", mean_amount: "Средняя сумма" };
const statuses = {
  ok: ["В пределах истории", "normal"],
  anomaly: ["Аномалия", "alert"],
  unavailable: ["Нет профиля", "neutral"],
  insufficient_history: ["Мало истории", "neutral"],
};
const sliderUnits = { lag: " мин", retries: "", queue: "%", throughput: "%" };
const storageKey = "dataguard-mvp-history-v1";

function formatRisk(value) {
  if (value > 0 && value < 0.001) return "< " + percent.format(0.001);
  if (value < 1 && value > 0.999) return "> " + percent.format(0.999);
  return percent.format(value);
}

function format(metric, value) {
  if (value === null) return "—";
  if (metric === "null_rate") return percent.format(value);
  return integer.format(value) + (metric === "mean_amount" ? " ₽" : "");
}

function readHistory() {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) || "[]");
    return Array.isArray(saved) ? saved.slice(0, 20) : [];
  } catch {
    return [];
  }
}

function appendRow(body, cells) {
  const row = body.insertRow();
  for (const value of cells) {
    const cell = row.insertCell();
    if (value instanceof Node) cell.append(value);
    else cell.textContent = value;
  }
}

function init(data) {
  const chooseScenario = el("scenario");
  const chooseMetric = el("metric");
  let current = null;
  let history = readHistory();

  function telemetry() {
    return Object.fromEntries(data.risk.features.map((feature) => [feature, Number(el(feature).value)]));
  }

  function showRisk(risk) {
    const high = risk >= data.risk.threshold;
    const label = el("risk-label");
    label.textContent = high ? "Выше порога" : "Ниже порога";
    label.classList.toggle("alert", high);
    el("risk-top").classList.toggle("attention", high);
    el("risk-top").classList.toggle("positive", !high);
    setText("risk-top", formatRisk(risk));
    setText("risk-value", formatRisk(risk));
    const meter = el("risk-meter");
    meter.value = risk;
    meter.classList.toggle("alert", high);
    for (const [feature, value] of Object.entries(telemetry())) {
      el(feature + "-value").value = value + sliderUnits[feature];
    }
  }

  function renderHistory() {
    el("history-empty").hidden = history.length > 0;
    el("history-table").hidden = history.length === 0;
    const rows = el("history-rows");
    rows.replaceChildren();
    for (const entry of history) {
      appendRow(rows, [
        new Date(entry.time).toLocaleTimeString("ru", { hour: "2-digit", minute: "2-digit", second: "2-digit" }),
        entry.label, integer.format(entry.flags), formatRisk(entry.risk),
      ]);
    }
  }

  function drawChart() {
    if (!current) return;
    const metric = chooseMetric.value;
    const { scenario, signals } = current;
    const signal = signals.find((item) => item.metric === metric);
    const series = scenario.history.slice(-30).concat([{ date: data.date, [metric]: signal.observed }]);
    const values = series.map((item) => item[metric]).filter(Number.isFinite);
    el("chart-empty").hidden = signal.observed !== null;
    const canvas = el("profile-chart");
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (width < 80 || height < 80 || values.length === 0) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    const ctx = canvas.getContext("2d");
    const palette = getComputedStyle(document.documentElement);
    ctx.scale(ratio, ratio);

    if (signal.center !== null) values.push(signal.center);
    const min = Math.min(...values);
    const max = Math.max(...values);
    const padding = (max - min || max || 1) * 0.13;
    const low = Math.max(0, min - padding);
    const high = max + padding;
    const left = width < 440 ? 67 : 84;
    const right = width - 18;
    const top = 21;
    const bottom = height - 33;
    const x = (index) => left + index / (series.length - 1) * (right - left);
    const y = (value) => bottom - (value - low) / (high - low) * (bottom - top);
    ctx.font = "11px IBM Plex Mono, monospace";
    ctx.textBaseline = "middle";
    ctx.fillStyle = palette.getPropertyValue("--muted").trim();
    ctx.strokeStyle = palette.getPropertyValue("--chart-grid").trim();
    ctx.lineWidth = 1;
    for (let tick = 0; tick <= 4; tick += 1) {
      const value = low + (high - low) * tick / 4;
      const lineY = y(value);
      ctx.beginPath();
      ctx.moveTo(left, lineY);
      ctx.lineTo(right, lineY);
      ctx.stroke();
      ctx.fillText(format(metric, value), 2, lineY);
    }
    const marks = width < 420 ? [0, 15, 30] : [0, 7, 15, 22, 30];
    ctx.textAlign = "center";
    for (const index of marks) {
      const label = series[index].date;
      ctx.fillText(label.slice(-2) + "." + label.slice(5, 7), x(index), height - 12);
    }

    if (signal.center !== null) {
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = palette.getPropertyValue("--chart-baseline").trim();
      ctx.beginPath();
      ctx.moveTo(left, y(signal.center));
      ctx.lineTo(right, y(signal.center));
      ctx.stroke();
      ctx.setLineDash([]);
    }

    let started = false;
    ctx.strokeStyle = palette.getPropertyValue("--accent").trim();
    ctx.lineWidth = 2;
    ctx.beginPath();
    for (const [index, day] of series.entries()) {
      if (!Number.isFinite(day[metric])) {
        started = false;
        continue;
      }
      if (started) ctx.lineTo(x(index), y(day[metric]));
      else ctx.moveTo(x(index), y(day[metric]));
      started = true;
    }
    ctx.stroke();

    if (signal.observed !== null) {
      const px = x(series.length - 1);
      const py = y(signal.observed);
      ctx.beginPath();
      ctx.arc(px, py, 8, 0, Math.PI * 2);
      ctx.fillStyle = palette.getPropertyValue("--panel-2").trim();
      ctx.fill();
      ctx.strokeStyle = signal.status === "anomaly" ? palette.getPropertyValue("--attention").trim() : palette.getPropertyValue("--accent").trim();
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(px, py, 3, 0, Math.PI * 2);
      ctx.fillStyle = ctx.strokeStyle;
      ctx.fill();
    }
    canvas.setAttribute("aria-label", names[metric] + " по дням, текущий день " + format(metric, signal.observed));
  }

  function updateScenario(resetTelemetry, save) {
    const scenario = data.scenarios[chooseScenario.value];
    if (resetTelemetry) {
      for (const [name, value] of Object.entries(scenario.telemetry)) el(name).value = value;
    }
    const { signals, risk } = runScenario(data, scenario.id, telemetry());
    current = { scenario, signals };
    const flags = signals.filter((item) => item.status === "anomaly").length;
    const rows = signals[0];
    setText("pipeline-summary", [scenario.product, scenario.engine, scenario.table].join(" · "));
    setText("scenario-event", scenario.event);
    setText("row-total", format("row_count", rows.observed));
    const change = rows.center ? (rows.observed - rows.center) / rows.center : null;
    setText("row-change", change === null ? "Дневной профиль" : (change > 0 ? "+" : "") + percent.format(change) + " к медиане");
    setText("flag-count", flags + " / " + signals.length);
    el("flag-count").classList.toggle("attention", flags > 0);
    setText("flag-description", "Историческое окно · " + scenario.history.length + " дней");
    const body = el("signal-rows");
    body.replaceChildren();
    for (const signal of signals) {
      const chip = document.createElement("span");
      const [text, tone] = statuses[signal.status];
      chip.className = "signal-status " + tone;
      chip.textContent = text;
      appendRow(body, [
        names[signal.metric], format(signal.metric, signal.observed), format(signal.metric, signal.center),
        signal.pValue === null ? "—" : decimal.format(signal.pValue), chip,
      ]);
    }
    showRisk(risk);
    drawChart();

    if (save) {
      history = [{ time: Date.now(), label: scenario.label, flags, risk }, ...history].slice(0, 20);
      try { localStorage.setItem(storageKey, JSON.stringify(history)); } catch {}
      renderHistory();
      setText("run-status", "Проверка выполнена. Аномальных метрик " + flags + ". Риск ETL " + formatRisk(risk));
    }
  }

  const evaluation = data.risk.evaluation;
  setText("evaluation", "Модель ETL обучена на " + data.risk.trainingSize +
    " синтетических прогонах. Порог подобран на отдельной выборке. На " + evaluation.test_size +
    " отложенных прогонах precision " + percent.format(evaluation.precision) +
    ", recall " + percent.format(evaluation.recall) + ", ложные тревоги " +
    percent.format(evaluation.false_positive_rate) + " среди штатных запусков.");
  setText("risk-threshold", "Порог сигнала · " + percent.format(data.risk.threshold));

  chooseScenario.addEventListener("change", () => updateScenario(true, false));
  chooseMetric.addEventListener("change", drawChart);
  el("run-check").addEventListener("click", () => updateScenario(false, true));
  el("telemetry").addEventListener("input", () => showRisk(inferRisk(data.risk, telemetry())));
  new ResizeObserver(drawChart).observe(el("profile-chart"));

  function highlightNavigation() {
    for (const anchor of document.querySelectorAll(".nav-link")) {
      const selected = anchor.hash === (location.hash || "#overview");
      anchor.classList.toggle("active", selected);
      if (selected) anchor.setAttribute("aria-current", "location");
      else anchor.removeAttribute("aria-current");
    }
  }
  window.addEventListener("hashchange", highlightNavigation);
  highlightNavigation();
  renderHistory();
  updateScenario(true, false);
  el("run-check").disabled = false;
}

try {
  const response = await fetch("./demo.json");
  if (!response.ok) throw new Error("Missing model artifact");
  init(await response.json());
} catch (error) {
  console.error(error);
  el("app-error").hidden = false;
  setText("app-error", "Не удалось загрузить данные и параметры моделей. Обнови страницу.");
}
