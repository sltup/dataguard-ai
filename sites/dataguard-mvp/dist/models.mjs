const midpoint = (values) => {
  const ordered = [...values].sort((a, b) => a - b);
  const mid = Math.floor(ordered.length / 2);
  return ordered.length % 2 ? ordered[mid] : (ordered[mid - 1] + ordered[mid]) / 2;
};

export function detect(history, value, alpha) {
  const observed = Number.isFinite(value) ? value : null;
  const signal = { observed, center: null, pValue: null, calibrationDays: 0 };
  if (observed === null) return { ...signal, status: "unavailable" };
  const clean = history.filter(Number.isFinite);
  const split = Math.floor(clean.length / 3);
  if (split < 10) return { ...signal, status: "insufficient_history" };
  const center = midpoint(clean.slice(0, split));
  const calibration = clean.slice(split);
  const distance = Math.abs(observed - center);
  const count = calibration.filter((sample) => Math.abs(sample - center) >= distance).length;
  const pValue = (count + 1) / (calibration.length + 1);
  const status = 1 / (calibration.length + 1) > alpha
    ? "insufficient_history" : pValue <= alpha ? "anomaly" : "ok";
  return { observed, center, pValue, calibrationDays: calibration.length, status };
}

export function inferRisk(model, telemetry) {
  const logit = model.features.reduce((sum, feature, index) => {
    const value = (telemetry[feature] - model.means[index]) / model.scales[index];
    return sum + model.weights[index] * value;
  }, model.bias);
  return 1 / (1 + Math.exp(-logit));
}

export function runScenario(data, id, telemetry) {
  const scenario = data.scenarios[id];
  if (!scenario) throw new RangeError("Неизвестный сценарий");
  const signals = Object.entries(scenario.current).map(([metric, value]) => {
    const values = scenario.history.map((day) => day[metric]);
    const history = metric === "row_count" && !values.some(Boolean) ? [] : values;
    return { metric, ...detect(history, value, data.alpha) };
  });
  return { signals, risk: inferRisk(data.risk, telemetry) };
}
