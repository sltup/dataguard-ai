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
  let account = null;
  let incident = null;
  let opener = launcher;
  let pending = null;

  function close(restoreFocus = false) {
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

  function setContext(next) {
    pending?.abort();
    pending = null;
    incident = next;
    submit.disabled = false;
    form.reset();
    results.replaceChildren();
    results.hidden = true;
    status.textContent = "";
    contextLine.hidden = !incident;
    el("agent-project").hidden = Boolean(incident);
    el("agent-context-label").textContent = incident ? `Инцидент №${incident.id} · ${incident.table_name}` : "";
    el("agent-question-label").textContent = incident ? "Вопрос об инциденте" : "Вопрос по проектам и ETL";
    form.elements.question.placeholder = incident ? "Что подтвердило восстановление?"
      : "Где упала загрузка ипотечного портфеля?";
    if (incident) form.elements.question.value = "Что произошло?";
  }

  function showAnswer(response) {
    status.textContent = response.status === "indexing"
      ? "Обновляю индекс проектов. Повтори поиск через несколько секунд."
      : response.decision === "unknown" ? "Не знаю. Недостаточно фактов для ответа."
      : response.evidence.length ? (response.mode === "ollama" ? "Ollama · " : "") + response.answer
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
      if (["job", "run", "passport", "reconciliation", "monitor_event"].includes(fact.kind)) {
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
    status.textContent = incident ? "Сверяюсь с историей инцидента…" : "Ищу в контексте твоих проектов…";
    results.replaceChildren();
    results.hidden = true;
    const { question, project, use_model } = form.elements;
    try {
      const response = await search({
        question: question.value,
        ...(incident ? { incident_id: incident.id } : { project: project.value }),
        use_model: use_model.checked,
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
      }
      account = next;
      launcher.hidden = !account;
      shortcut.hidden = !account;
      if (account && view.defaultView?.location.hash === "#workspace-agent" && panel.hidden) open(launcher);
    },
  };
}
