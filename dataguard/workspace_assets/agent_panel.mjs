import {reviewPanel} from "./discovery.mjs";

export function setupAgentPanel({ search, discover, parallel, openSource, openFormula, loadModels, view = document }) {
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
  const regulation = el("agent-regulation");
  const report = el("agent-report-date");
  const confirmed = el("agent-product-confirm");
  const productCheck = () => ["payment_days", "mpl_universal", "mpl_mfo"].includes(regulation.value);
  const checking = () => Boolean(regulation.value && regulation.value !== "library");
  const choice = el("agent-choice");
  const models = new Map();
  let menuRevision = 0;
  const hints = {
    index: "Без отправки данных и расхода квоты. Сложные формулировки могут потребовать уточнения.",
    gemini: "Gemini выбирает факты без нагрузки на твой компьютер. Нужны сеть и квота. Получает обезличенные карточки.",
    external: "Можно выбрать другую модель. Качество зависит от сервиса, возможны задержки и расходы по тарифу.",
    ollama: "Вопрос и факты остаются на сервере. Нужна память для модели, ответ может занять больше времени.",
  };
  function explainChoice() {
    const provider = models.get(choice.value)?.provider || "index";
    el("agent-tradeoff").textContent = hints[provider];
    el("agent-disclosure").hidden = !["gemini","external"].includes(provider);
  }
  function resetExternal() {
    choice.value = "index";
    explainChoice();
  }
  choice.addEventListener("change", explainChoice);
  function renderModels() {
    const options = [option("index","Локальный поиск · без LLM")];
    for (const [provider,label] of [["gemini","Gemini"],["external","Другой API"],["ollama","На сервере"]]) {
      if (incident && provider !== "ollama") continue;
      const entries = [...models].filter(([,m]) => m.provider === provider);
      for (const [key,m] of entries) {
        const name = provider === "gemini" && /^gemini-[0-9.]+-flash(-lite)?$/.test(m.model)
          ? m.model.split("-").map(word => word[0].toUpperCase()+word.slice(1)).join(" ")
          : label+" · "+m.model;
        options.push(option(key,name));
      }
      if (!entries.length) {
        const missing = option("",label+" · не настроено");
        missing.disabled = true;
        options.push(missing);
      }
    }
    choice.replaceChildren(...options);
    resetExternal();
  }
  async function refreshModels(username) {
    const revision = ++menuRevision;
    models.clear();
    renderModels();
    if (!username || !loadModels) return;
    try {
      const data = await loadModels();
      if (revision !== menuRevision) return;
      for (const m of data.models) models.set(m.provider+"/"+m.model,m);
      renderModels();
    } catch { /* Local search remains available. */ }
  }
  const sources = new Map();
  let account = null;
  let incident = null;
  let opener = launcher;
  let pending = null;
  let reviewVersion = 0;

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
    (checking() ? report : form.elements.question).focus({ preventScroll: true });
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
    reviewVersion++;
    pending?.abort();
    pending = null;
    submit.disabled = false;
    results.replaceChildren();
    results.hidden = true;
    status.textContent = "";
  }

  function sheetState() {
    confirmed.checked = false;
    el("agent-product-field").hidden = !productCheck();
    el("agent-product-links").hidden = !productCheck();
    if (productCheck()) {
      el("agent-product-example").href = "/api/agent/product-example/" + regulation.value + ".csv";
      el("agent-product-source").href = regulation.value === "payment_days"
        ? "https://www.cbr.ru/explan/Psystem/"
        : "https://www.cbr.ru/rbr/dir_decisions/rsd_2026-07-24_35_01/";
    }
    report.min = regulation.value.startsWith("mpl_") ? "2026-10-01" : "2026-01-01";
    report.max = productCheck() ? "2026-12-31" : "2026-12-18";
    const source = sources.get(sheet.value);
    const library = regulation.value === "library";
    const check = checking();
    el("agent-regulation-field").hidden = Boolean(incident);
    el("agent-report-field").hidden = !check;
    el("agent-question-field").hidden = check;
    form.elements.question.disabled = check;
    sheet.required = report.required = check;
    report.disabled = !check;
    el("agent-project").hidden = Boolean(incident || regulation.value);
    el("agent-regulation-help").hidden = !regulation.value;
    el("agent-regulation-help").textContent = library
      ? "Попробуй «Объясни 590-П», «Поправки к 590-П», «112-П стр. 42», «Разбор 33н», «НДС п. 38.20» или «Basel CET1»."
      : regulation.value === "basel" ? "Справочные ориентиры Basel. Для проверки требований ЦБ РФ выбери соответствующий периметр банка. Нужен отчёт Excel или CSV за 01.01–18.12.2026 в процентах."
      : !sources.size ? "Сначала загрузи отчёт Excel или CSV в «Мои подключения»."
      : regulation.value === "payment_days" ? "762-П · выбери день предъявления в 2026 году. Одна строка на попытку. Поля org, doc, kind, issued, attempt, submitted. Дата исполнения не подходит."
      : productCheck() ? "IV квартал 2026 · одна строка на сегмент и дату. Нужны report_date, org, scope, segment, complete, closed и суммы total, part1, part2. Банкам для card и cash нужен long_part."
      : "Одна строка на дату. Значения в процентах, например 8 для 8%. Период с 01.01 по 18.12.2026.";
    submit.textContent = regulation.value === "basel" ? "Сравнить с Basel" : check ? "Проверить нормативы" : "Найти ответ";
    if (sheet.children.length) sheet.children[0].textContent = check ? "Выбери Excel или CSV" : "Проекты и ETL";
    el("agent-sheet-field").hidden = Boolean(incident) || library || !sources.size;
    el("agent-model").hidden = Boolean(source || regulation.value);
    el("agent-examples").hidden = !source || Boolean(regulation.value);
    form.elements.project.readOnly = Boolean(source);
    if (source) form.elements.project.value = source.project;
    el("agent-history-help").hidden = Boolean(source || incident || regulation.value);
    el("agent-question-label").textContent = library ? "Код норматива или ключевые слова" : source ? "Вопрос по таблице"
      : incident ? "Вопрос об инциденте" : "Вопрос по проектам и ETL";
    form.elements.question.placeholder = library ? "Н6 или risk data aggregation" : source ? "Сколько строк?"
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

  regulation.addEventListener("change", () => {
    clearAnswer();
    if (regulation.value === "library") {
      sheet.value = "";
      form.elements.project.value = "";
    }
    sheetState();
  });
  report.addEventListener("input", () => {
    confirmed.checked = false;
    clearAnswer();
  });
  confirmed.addEventListener("change", clearAnswer);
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
    renderModels();
    report.value = regulation.value = "";
    sheet.value = "";
    sheetState();
    contextLine.hidden = !incident;
    el("agent-project").hidden = Boolean(incident);
    el("agent-context-label").textContent = incident ? `Инцидент №${incident.id} · ${incident.table_name}` : "";
    if (incident) form.elements.question.value = "Что произошло?";
  }

  const trustedSource = /^https:\/\/((?:www\.)?cbr\.ru|www\.bis\.org|legalacts\.ru\/doc|minfin\.gov\.ru\/common\/upload\/library)\//;
  function formulaLink(fact,box) {
    if (!openFormula || !fact.formula_id || fact.source!=="basel_math") return;
    const b=view.createElement("button");
    b.type="button";
    b.className="secondary";
    b.dataset.formula=fact.formula_id;
    b.textContent="Открыть расчёт";
    b.addEventListener("click",()=>openFormula(fact.formula_id,fact.reference));
    box.append(b);
  }

  function showAnswer(response,query) {
    status.textContent = response.status === "indexing"
      ? "Обновляю индекс проектов. Повтори поиск через несколько секунд."
      : response.decision === "unknown" ? "Не знаю. " + (response.hint || "Недостаточно фактов для ответа.")
      : response.evidence.length ? ({ollama:"Локальная модель · ",gemini:"Gemini · ",external:"Внешний API · "}[response.mode] || "") + response.answer
        : "По этому вопросу в твоих проектах пока нет подходящих материалов.";
    const first = response.evidence[0];
    const isNumber = value => /^[0-9]{1,12}-(И|П|У|ФЗ|МР|ОР)$/.test(value);
    const related = regulation.value === "library" && first?.relation && isNumber(first.target)
      && Number.isSafeInteger(first.related_count);
    if (related) {
      status.textContent = first.target + " · показано " + response.evidence.length + " из " + first.related_count
        + (response.evidence.some(f=>f.reading)
          ? ". Разобраны отдельные пункты. Сверьте редакцию на дату отчёта."
          : ". Связи найдены по заголовкам. Действие документа и дату вступления в силу нужно сверить отдельно.");
    }
    for (const fact of response.evidence) {
      const item = view.createElement("li");
      const title = view.createElement("strong");
      title.textContent = fact.kind === "monitor_event"
        ? fact.title + " · " + new Date(fact.observed_at).toLocaleString("ru")
        : fact.project + " · " + fact.title;
      const category = { data_quality: "Качество данных", regulatory_threshold: "Отклонение от норматива",
        benchmark: "Отклонение от ориентира Basel", review: "Уточнить условия" }[fact.signal];
      if (category) title.textContent = category + " · " + fact.title;
      if (fact.framework && fact.kind !== "sheet") {
        const label = ({basel:"Ориентир Basel", cbr:"ЦБ РФ", minfin:"Минфин", fns:"ФНС"})[fact.framework] || "Публикация";
        const priority = fact.severity === "critical" ? "Критично · " : "";
        const detail = category && !["benchmark", "regulatory_threshold"].includes(fact.signal) ? category + " · " : "";
        const issuer = fact.title.startsWith(label + " ") ? "" : label + " · ";
        title.textContent = priority + issuer + detail + fact.title;
      }
      if (related) {
        const label = {amendment:"Поправки", letter:"Письмо или рекомендации",
          repeal:"Отмена или приостановление", mention:"Упоминание"}[fact.relation];
        title.textContent = (label || "Публикация") + " · " + fact.title;
      }
      item.append(title);
      const reading = related && fact.reading;
      if (reading) {
        for (const line of [reading.change,reading.timing]) {
          const body = view.createElement("p");
          body.textContent = line;
          item.append(body);
        }
      } else if (related) {
        const details = view.createElement("details");
        const more = view.createElement("summary");
        more.textContent = "Подробнее";
        const body = view.createElement("p");
        body.textContent = fact.summary;
        details.append(more, body);
        item.append(details);
      } else if (fact.summary !== response.answer || response.decision === "unknown") {
        const body = view.createElement("p");
        body.textContent = fact.summary;
        item.append(body);
      }
      if ((fact.kind === "regulation" || fact.guide) && fact.next_step) {
        const step = view.createElement("p");
        step.textContent = fact.next_step;
        item.append(step);
      }
      if (["regulation", "publication"].includes(fact.kind) && trustedSource.test(fact.url)) {
        const link = view.createElement("a");
        link.href = fact.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = fact.document ? fact.document + " · " + fact.clause + " ↗" : fact.clause + " ↗";
        if (related) link.textContent = "Источник ЦБ ↗";
        item.setAttribute("data-check", fact.severity === "advisory" ? "advisory" : fact.status || "reference");
        if (/^(?:official|verified)?[0-9]+$/.test(fact.cbr_pdf) && /^[a-f0-9]{64}$/.test(fact.sha256)) {
          const pages = reading ? [["Изменение",reading.page],["Сроки",reading.timing_page]]
            : [["Открыть локальный PDF",fact.page]];
          for (const [label,n] of pages) {
            const local = view.createElement("a");
            const page = Number.isSafeInteger(n) && n > 0 ? n : null;
            local.href = `/api/agent/cbr/${fact.cbr_pdf}/${fact.sha256}.pdf` + (page ? "#page=" + page : "");
            local.target = "_blank";
            local.rel = "noopener noreferrer";
            const total = page && Number.isInteger(fact.page_count) && fact.page_count >= page
              ? " из " + fact.page_count : "";
            local.textContent = label + (page ? " · с. " + page + total : "");
            item.append(local, " · ");
          }
        } else if (fact.local_pdf && Number.isInteger(fact.page)) {
          const local = view.createElement("a");
          local.href = "/api/agent/basel.pdf#page=" + fact.page;
          local.target = "_blank";
          local.rel = "noopener noreferrer";
          local.textContent = "Открыть локальный PDF · с. " + fact.page;
          item.append(local, " · ");
        }
        item.append(link);
      }
      formulaLink(fact,item);
      const number = fact.guide ? fact.number : related && fact === first ? fact.target : null;
      if (regulation.value === "library" && isNumber(number)) {
        const button = view.createElement("button");
        button.type = "button";
        button.className = "secondary";
        button.textContent = related ? "Исходный документ · " + number : "Связанные публикации";
        button.addEventListener("click", () => {
          if (regulation.value !== "library" || pending) return;
          form.elements.question.value = related ? number : "Что связано с " + number + "?";
          form.requestSubmit();
        });
        item.append(button);
      }
      if (fact.records?.length) {
        const details = view.createElement("details");
        const heading = view.createElement("summary");
        heading.textContent = fact.control_status
          ? "Показать попытки · " + fact.records.length + " из " + fact.count
          : "Показать полные строки · " + fact.records.length;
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
    if (response.examples?.length) {
      const item = view.createElement("li");
      const details = view.createElement("details");
      const heading = view.createElement("summary");
      heading.textContent = "Примеры из источников · " + response.examples.length;
      const note = view.createElement("p");
      note.textContent = "Иллюстрации для пояснения. В проверках эти значения не используются.";
      details.append(heading, note);
      for (const example of response.examples) {
        const sample = view.createElement("p");
        sample.textContent = example.summary;
        details.append(sample);
        formulaLink(example,details);
        if (trustedSource.test(example.url)) {
          const link = view.createElement("a");
          link.href = example.url;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          link.textContent = example.title + " · " + example.clause + " ↗";
          details.append(link);
        }
      }
      item.append(details);
      results.append(item);
    }
    if (response.discovery) {
      if (response.hint && response.evidence.length) status.textContent+=" "+response.hint;
      const version=reviewVersion;
      const block=view.createElement("li");
      const pane=reviewPanel(view,block,response.discovery,{query},discover,()=>account && version===reviewVersion,parallel);
      pane.open=!response.evidence.length;
      results.append(block);
    }
    results.hidden = !response.evidence.length && !response.examples?.length && !response.discovery;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!account || pending) return;
    if (checking() && (!sources.has(sheet.value) || !report.value)) {
      status.textContent = "Выбери загруженный отчёт и дату проверки.";
      return;
    }
    if (productCheck() && !confirmed.checked) {
      status.textContent = "Подтверди применимость проверки к выбранной витрине.";
      return;
    }
    const request = new AbortController();
    pending = request;
    submit.disabled = true;
    const source = sources.get(sheet.value);
    status.textContent = regulation.value === "library" ? "Ищу в публикациях…" : source ? "Проверяю данные листа…"
      : incident ? "Сверяюсь с историей инцидента…" : "Ищу в контексте твоих проектов…";
    results.replaceChildren();
    results.hidden = true;
    const { question, project } = form.elements;
    const query=question.value.trim();
    reviewVersion++;
    const model = !regulation.value && !source && models.get(choice.value);
    const sendExternal = !incident && ["gemini","external"].includes(model?.provider);
    resetExternal();
    try {
      const response = await search({
        question: checking() ? "Проверить нормативы · " + regulation.value + " · " + report.value : question.value,
        ...(regulation.value ? { regulation: regulation.value } : {}),
        ...(checking() ? { report_date: report.value } : {}),
        ...(productCheck() ? { product_confirmed: true } : {}),
        ...(regulation.value === "library" ? {} : incident ? { incident_id: incident.id } : source || { project: project.value }),
        use_model: model?.provider === "ollama",
        ...(sendExternal ? { provider: model.provider, model: model.model } : {}),
      }, request.signal);
      if (pending === request) showAnswer(response,query);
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
        void refreshModels(next);
      }
      account = next;
      launcher.hidden = !account;
      shortcut.hidden = !account;
      if (account && view.defaultView?.location.hash === "#workspace-agent" && panel.hidden) open(launcher);
    },
  };
}
