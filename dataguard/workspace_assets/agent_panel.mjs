export function setupAgentPanel({ search, openSource, view = document }) {
  const el = (id) => view.getElementById(id);
  const panel = el("workspace-agent");
  const launcher = el("agent-launcher");
  const shortcut = el("agent-link");
  const form = el("agent-search");
  const submit = el("agent-submit");
  const status = el("agent-search-status");
  const results = el("agent-search-results");
  const contextLine = el("agent-context");
  const sheet = el("agent-sheet");
  const external = el("agent-external");
  function resetExternal() {
    external.checked = false;
    el("agent-disclosure").hidden = true;
  }
  external.addEventListener("change", () => {
    if (external.checked) form.elements.use_model.checked = false;
    el("agent-disclosure").hidden = !external.checked;
  });
  form.elements.use_model.addEventListener("change", resetExternal);
  const sources = new Map();
  let account = null;
  let incident = null;
  let opener = launcher;
  let pending = null;

  function close(restoreFocus = false) {
    resetExternal();
    if (panel.hidden) return;
    panel.hidden = true;
    launcher.setAttribute("aria-expanded", "false");
    shortcut.setAttribute("aria-expanded", "false");
    if (restoreFocus) (opener.closest("[hidden]") ? launcher : opener).focus({ preventScroll: true });
  }

  function open(trigger) {
    if (!account) return;
    opener = trigger;
    panel.hidden = false;
    launcher.setAttribute("aria-expanded", "true");
    shortcut.setAttribute("aria-expanded", "true");
    form.elements.question.focus({ preventScroll: true });
  }

  for (const trigger of [launcher, shortcut]) {
    trigger.addEventListener("click", () => {
      if (panel.hidden) open(trigger);
      else close(true);
    });
  }
  el("agent-close").addEventListener("click", () => close(true));
  el("agent-clear-context").addEventListener("click", () => {
    setContext(null);
    form.elements.question.focus({ preventScroll: true });
  });
  view.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !event.defaultPrevented && !panel.hidden) {
      event.preventDefault();
      close(true);
    }
  });

  function clearAnswer() {
    resetExternal();
    pending?.abort();
    pending = null;
    submit.disabled = false;
    results.replaceChildren();
    results.hidden = true;
    status.textContent = "";
  }

  function sheetState() {
    const source = sources.get(sheet.value);
    el("agent-sheet-field").hidden = Boolean(incident) || !sources.size;
    el("agent-model").hidden = Boolean(source);
    el("agent-examples").hidden = !source;
    form.elements.project.readOnly = Boolean(source);
    if (source) form.elements.project.value = source.project;
    el("agent-external-field").hidden = Boolean(source || incident);
    el("agent-history-help").hidden = Boolean(source || incident);
    el("agent-question-label").textContent = source ? "Вопрос по таблице"
      : incident ? "Вопрос об инциденте" : "Вопрос по проектам и ETL";
    form.elements.question.placeholder = source ? "Сколько строк?"
      : incident ? "Что подтвердило восстановление?" : "Где упала загрузка ипотечного портфеля?";
  }

  function option(value, text) {
    const item = view.createElement("option");
    item.value = value;
    item.textContent = text;
    return item;
  }

  function setSources(profiles) {
    const previous = sheet.value;
    sources.clear();
    const projects = new Set();
    const options = [option("", "Проекты и ETL")];
    for (const profile of profiles) {
      const project = profile.project || (profile.engine === "duckdb" ? "Личное" : profile.label);
      projects.add(project);
      if (profile.engine !== "duckdb") continue;
      for (const { table } of profile.sheets) {
        const key = JSON.stringify([profile.id, table]);
        sources.set(key, { connection_id: profile.id, table, project });
        options.push(option(key, project + " · " + profile.label + " · " + table + " (#" + profile.id + ")"));
      }
    }
    el("agent-projects").replaceChildren(...Array.from(projects, (name) => option(name, name)));
    sheet.replaceChildren(...options);
    sheet.value = sources.has(previous) ? previous : "";
    if (previous && !sheet.value) clearAnswer();
    sheetState();
  }

  sheet.addEventListener("change", () => {
    clearAnswer();
    if (!sheet.value) form.elements.project.value = "";
    sheetState();
  });
  form.elements.project.addEventListener("input", clearAnswer);

  function setContext(next) {
    clearAnswer();
    incident = next;
    form.reset();
    sheet.value = "";
    sheetState();
    contextLine.hidden = !incident;
    el("agent-project").hidden = Boolean(incident);
    el("agent-context-label").textContent = incident ? `Инцидент №${incident.id} · ${incident.table_name}` : "";
    if (incident) form.elements.question.value = "Что произошло?";
  }

  function showAnswer(response) {
    status.textContent = response.status === "indexing"
      ? "Обновляю индекс проектов. Повтори поиск через несколько секунд."
      : response.decision === "unknown" ? "Не знаю. " + (response.hint || "Недостаточно фактов для ответа.")
      : response.evidence.length ? (response.mode === "ollama" ? "Ollama · " : response.mode === "external" ? "Внешний API · " : "") + response.answer
        : "По этому вопросу в твоих проектах пока нет подходящих материалов.";
    for (const fact of response.evidence) {
      const item = view.createElement("li");
      const title = view.createElement("strong");
      title.textContent = fact.kind === "monitor_event"
        ? fact.title + " · " + new Date(fact.observed_at).toLocaleString("ru")
        : fact.project + " · " + fact.title;
      item.append(title);
      if (fact.summary !== response.answer || response.decision === "unknown") {
        const body = view.createElement("p");
        body.textContent = fact.summary;
        item.append(body);
      }
      if (fact.records?.length) {
        const details = view.createElement("details");
        const heading = view.createElement("summary");
        heading.textContent = "Показать полные строки · " + fact.records.length;
        details.append(heading);
        for (const record of fact.records) {
          const text = view.createElement("p");
          text.textContent = Object.entries(record).map(([field, value]) => field + " — " + (value ?? "NULL")).join("\n");
          details.append(text);
        }
        item.append(details);
      }
      if (["job", "run", "passport", "reconciliation", "monitor_event", "sheet"].includes(fact.kind)) {
        const button = view.createElement("button");
        button.type = "button";
        button.className = "secondary";
        button.textContent = fact.kind === "monitor_event" ? "К событию в карточке" : "Открыть источник";
        button.addEventListener("click", () => openSource(fact));
        item.append(button);
      }
      results.append(item);
    }
    results.hidden = response.evidence.length === 0;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!account || pending) return;
    const request = new AbortController();
    pending = request;
    submit.disabled = true;
    const source = sources.get(sheet.value);
    status.textContent = source ? "Проверяю данные листа…"
      : incident ? "Сверяюсь с историей инцидента…" : "Ищу в контексте твоих проектов…";
    results.replaceChildren();
    results.hidden = true;
    const { question, project, use_model } = form.elements;
    const sendExternal = !source && !incident && external.checked;
    resetExternal();
    try {
      const response = await search({
        question: question.value,
        ...(incident ? { incident_id: incident.id } : source || { project: project.value }),
        use_model: !source && !sendExternal && use_model.checked,
        ...(sendExternal ? { provider: "external" } : {}),
      }, request.signal);
      if (pending === request) showAnswer(response);
    } catch (error) {
      if (pending === request) status.textContent = error.message || "Не удалось получить ответ.";
    } finally {
      if (pending === request) {
        pending = null;
        submit.disabled = false;
      }
    }
  });

  return {
    close,
    setSources,
    openIncident(next, trigger) {
      if (!account) return;
      if (incident?.id !== next.id) setContext(next);
      open(trigger);
    },
    setAccount(username) {
      const next = username || null;
      if (account !== next) {
        close();
        setContext(null);
        setSources([]);
      }
      account = next;
      launcher.hidden = !account;
      shortcut.hidden = !account;
      if (account && view.defaultView?.location.hash === "#workspace-agent" && panel.hidden) open(launcher);
    },
  };
}
