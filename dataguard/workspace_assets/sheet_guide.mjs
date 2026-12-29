// No automatic upload when a file is selected. Validate the static envelope in the browser first.
const plural=new Intl.PluralRules("ru-RU");
export function rowCount(n) {
  return Number(n).toLocaleString("ru-RU")+" "+({one:"строка",few:"строки",many:"строк",other:"строк"})[plural.select(n)];
}
export function problem(file) {
  if (!file) return "Выбери файл.";
  if (!file.size) return "Файл пуст. Добавь заголовки и хотя бы одну строку.";
  if (file.size>8*1024*1024) return "Размер больше 8 МБ. Раздели выгрузку на части или выбери подключение к хранилищу.";
  if (/\.xlsm$/i.test(file.name)) return "Макросы не поддерживаются. Экспортируй данные без макросов в XLSX или CSV.";
  if (!/^.+\.(xlsx|csv|json|jsonl|ndjson|xml)$/i.test(file.name)||/[\/\\\u0000-\u001f]/.test(file.name)||file.name.length>180)
    return "Проверь формат и имя. Экспортируй данные в XLSX, CSV, JSON, JSONL, NDJSON или XML.";
  return "";
}

export function explanation(s) {
  const title={missing:"Вспомогательная таблица",review:"Нужно проверить строки",ready:"Базовый стандарт выполнен"}[s.status];
  const lines=[title];
  if (s.status==="missing") {
    lines.push("Для витрины нужны бизнес-дата и ключ. Проверь заполнение, состав ключа и формат даты. Можно использовать как справочник в конструкторе.");
    if (!s.date&&s.date_options?.length>1) lines.push("Варианты даты · "+s.date_options.join(", ")+". Выбери нужную при сборке.");
  } else {
    lines.push("Дата — "+s.date+". Ключ — "+s.keys.join(" + ")+".");
    if (s.status==="review") lines.push("Ошибок дат "+s.invalid_dates+", пустых ключей "+s.incomplete_keys+", повторов "+s.duplicates+
        ". Сверь исходные записи или добавь поле к ключу.");
  }
  if (s.history) lines.push("Поля истории заполнены. Интервалы согласованы.");
  else if (s.missing_history.length) lines.push("Для истории добавь "+s.missing_history.join(", ")+".");
  else lines.push("Для истории сверь интервалы, пропуски и повторы на срезе.");
  return lines;
}

export function setupSheetGuide({api,form}) {
  const file=form.elements.workbook,inspect=document.getElementById("sheet-inspect");
  const submit=form.querySelector('button[type="submit"]'),box=document.getElementById("sheet-check");
  let generation=0,controller;
  function reset(){
    generation++;
    controller?.abort();
    inspect.disabled=true;
    submit.disabled=false;
    box.replaceChildren();box.hidden=true;
  }
  function show(msg,warn=false){
    box.hidden=false;
    box.replaceChildren();
    const p=document.createElement("p");p.textContent=msg;
    p.className=warn?"bad":"";
    box.append(p);
  }
  file.addEventListener("change",()=>{
    reset();
    const current=file.files[0];
    if (!current) return;
    const issue=problem(current);
    inspect.disabled=submit.disabled=!!issue;
    show(issue||"Можно проверить структуру на сервере DataGuard без сохранения файла в проекте.",!!issue);
  });
  form.addEventListener("reset",reset);
  inspect.onclick=async()=>{
    const current=file.files[0];
    if (problem(current)) return;
    reset();
    const ticket=generation;
    controller=new AbortController();
    submit.disabled=true;
    show("Проверяю структуру, даты и ключи…");
    try {
      const result=await api("excel/inspect",current,controller.signal);
      if (ticket!==generation||file.files[0]!==current) return;
      if (!result.temporary) throw Error();
      show("Проверено без сохранения · листов "+result.sheets.length);
      for (const sheet of result.sheets) {
        const card=document.createElement("div"),title=document.createElement("strong"),s=sheet.standard;
        card.className="sheet-verdict "+s.status;
        const [heading,...lines]=explanation(s);
        title.textContent=sheet.table+" · "+heading+" · "+rowCount(sheet.rows);
        card.append(title);
        for (const line of lines) {
          const p=document.createElement("p");p.textContent=line;card.append(p);
        }
        box.append(card);
      }
    } catch (e) {
      if (ticket!==generation) return;
      show([400,413,415].includes(e.status)?e.message:"Не удалось проверить файл. Проверь доступ и повтори попытку.",true);
    } finally {if (ticket===generation) {inspect.disabled=false;submit.disabled=false;}}
  };
  return {reset};
}
