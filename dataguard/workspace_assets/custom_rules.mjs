export function confirmation(draft, answer, seconds) {
  if (!draft || !["yes", "no"].includes(answer) || draft.boundary_ok !== (answer === "yes")) {
    throw new Error("На границе получается другой ответ. Проверь знак сравнения и исправь условие.");
  }
  return { token: draft.token, confirmed: true, interval_seconds: Number(seconds), boundary_ok: answer === "yes" };
}

export function reading(item) {
  const labels = {pass: "Соблюдено", breach: "Нарушение", error: "Ошибка чтения", paused: "На паузе",
    pending: "Ожидает проверки", unknown: "Нет данных"};
  return [labels[item.status] || "Нет результата", item.detail].filter(Boolean).join(" · ");
}

export async function openSchema(api, editor, source, engine, password) {
  const {columns, limited} = await api("rules/schema", {...source, password});
  editor.open(source, engine, columns, {limited});
}

export function setupRules({ api, sourceLink, monitorTime, refreshMonitorList, message }) {
  const el = id => document.getElementById("rule-" + id);
  const editor = el("editor"), form = el("form"), verify = el("confirm"), note = el("note");
  const home = editor.nextElementSibling;
  let source = null, revision = 0, draft = null, rendered = "", session = 0;

  function status(text = "", error = false) {
    note.classList.toggle("error", error);
    note.textContent = text;
  }

  function invalidate() {
    revision++;
    draft = null;
    verify.hidden = true;
    verify.reset();
    el("preview").disabled = false;
    verify.querySelector("button").disabled = false;
    status();
  }

  function reset() {
    invalidate();
    source = null;
    form.reset();
    editor.open = false;
    editor.hidden = true;
    el("fields").hidden = true;
    el("fields").open = false;
    el("field-list").textContent = el("field-count").textContent = "";
    if (editor.parentElement === el("dock")) home.before(editor);
    el("extraction").hidden = true;
    el("column").replaceChildren();
    for (const key of ["examples", "target", "meaning", "policy", "example", "boundary"]) el(key).textContent = "";
  }

  function open(mart, engine, columns, schema = null) {
    reset();
    editor.hidden = !mart || !["duckdb", "postgres", "greenplum", "impala"].includes(engine);
    if (editor.hidden) return;
    source = { id: mart.id, table: mart.table };
    const field = columns.find(c => /int|decimal|numeric|float|double|real/i.test(c.type))?.name;
    const example = "Доля пропусков в «" + (field || columns[0]?.name || "amount") + "» не более 5%";
    el("text").placeholder = example;
    el("examples").textContent = ["Количество строк не менее 100", example, field && "Значение «" + field + "» >= 0"]
      .filter(Boolean).join("   ·   ");
    if (schema) {
      el("dock").append(editor);
      editor.open = true;
      el("fields").hidden = false;
      el("field-count").textContent = mart.table + " · доступно полей " + columns.length
        + (schema.limited ? " · показана часть схемы" : "") + " · без чтения строк";
      el("field-list").textContent = columns.map(c => c.name + "   " + c.type).join("\n");
      el("text").focus({preventScroll: true});
      editor.scrollIntoView({block: "start"});
    }
    const distributed = ["impala", "greenplum"].includes(engine);
    el("slice").hidden = !distributed;
    el("column").required = el("date").required = distributed;
    el("column").add(new Option("Выбери поле DATE", ""));
    for (const c of columns) if (/^date$/i.test(c.type)) el("column").add(new Option(c.name, c.name));
    if (distributed && el("column").options.length === 1) status("В профиле нет поля DATE для безопасного среза.", true);
  }

  form.addEventListener("input", invalidate);
  el("file").addEventListener("change", async () => {
    const file = el("file").files[0];
    if (!source || !file) return;
    invalidate();
    const version = revision;
    el("file").value = "";
    el("preview").disabled = true;
    el("text").value = "";
    el("extraction").hidden = true;
    status("Читаю текст документа…");
    try {
      if (file.size > 1048576) throw new Error("Выбери документ размером до 1 МБ.");
      const data = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(",")[1]);
        reader.onerror = () => reject(new Error("Не удалось прочитать файл."));
        reader.readAsDataURL(file);
      });
      if (version !== revision) return;
      const result = await api("rules/document", {format: file.name.split(".").pop().toLowerCase(), data});
      if (version !== revision) return;
      el("text").value = result.text;
      el("extraction").hidden = false;
      status();
    } catch (e) {
      if (version === revision) status(e.message, true);
    } finally {
      if (version === revision) el("preview").disabled = false;
    }
  });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!source) return;
    invalidate();
    const version = revision;
    const text = el("text").value.trim();
    if (text.length > 700) return status("Оставь одно самостоятельное условие до 700 символов.", true);
    el("preview").disabled = true;
    status("Сверяю условие со схемой витрины…");
    try {
      const result = await api("rules/preview", {...source, text, advise: el("advise").checked,
        day_column: el("column").value, day: el("date").value});
      if (version !== revision) return;
      if (result.status !== "ready") return status(result.question, true);
      draft = result;
      el("target").textContent = result.source + "   ·   " + result.scope;
      el("meaning").textContent = result.summary;
      el("policy").textContent = result.policy;
      el("example").textContent = result.examples;
      el("boundary").textContent = "При значении " + result.boundary + " всё в порядке?";
      verify.hidden = false;
      status();
      if (result.credential_env) {
        verify.querySelector("button").disabled = true;
        status("Перед включением задай секрет на сервере в переменной " + result.credential_env + " и повтори разбор.", true);
      }
    } catch (e) {
      if (version === revision) status(e.message, true);
    } finally {
      if (version === revision) el("preview").disabled = false;
    }
  });

  verify.addEventListener("submit", async event => {
    event.preventDefault();
    const version = revision;
    try {
      const body = confirmation(draft, el("answer").value, el("interval").value);
      verify.querySelector("button").disabled = true;
      await api("rules/confirm", body);
      if (version !== revision) return;
      invalidate();
      status("Мониторинг включён. Первая проверка поставлена в очередь. ");
      const link = document.createElement("a");
      link.href = "#rule-list-panel";
      link.textContent = "Мои правила ↗";
      note.append(link);
      await refreshMonitorList();
    } catch (e) {
      if (version === revision) status(e.message, true);
    } finally {
      if (version === revision) verify.querySelector("button").disabled = false;
    }
  });

  function render(items) {
    const signature = JSON.stringify(items);
    if (signature === rendered) return;
    rendered = signature;
    const list = el("list");
    list.replaceChildren();
    el("list-panel").hidden = !items.length;
    for (const item of items) {
      const row = list.insertRow();
      const cell = (main, sub) => {
        const node = row.insertCell();
        node.append(main);
        const info = document.createElement("small");
        info.textContent = sub;
        node.append(info);
        return node;
      };
      cell(sourceLink(item.id, item.table, item.label), item.label);
      cell(item.summary, item.scope);
      cell(reading(item), item.checked_at ? monitorTime(item.checked_at) : "").dataset.status = item.status;
      cell(item.interval_seconds + " с", item.next_at ? "Далее " + monitorTime(item.next_at * 1000) : "");
      const action = document.createElement("button");
      const paused = item.status === "paused";
      action.className = "secondary";
      action.textContent = paused ? "Возобновить" : "Пауза";
      action.addEventListener("click", async () => {
        const current = session;
        action.disabled = true;
        try {
          await api("rules/" + (paused ? "resume" : "pause"), {token: item.token});
          if (current === session) await refreshMonitorList();
        } catch (e) {
          if (current === session) message(e.message, true);
        } finally { action.disabled = false; }
      });
      row.insertCell().append(action);
    }
  }

  return { open, reset, render, clear() { session++; reset(); render([]); } };
}
