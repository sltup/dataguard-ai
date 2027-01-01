const kind = { income: "Доходы", expense: "Расходы", unknown: "Без оценки" };
const action = { removed: "Пропала", added: "Добавлена", changed: "Изменена" };

function amount(raw, signed = false) {
  const [whole, fraction] = raw.split(".");
  const prefix = signed && raw !== "0" && !raw.startsWith("-") ? "+" : "";
  return prefix + whole.replace(/\B(?=(\d{3})+(?!\d))/g, " ") + (fraction ? "," + fraction : "");
}

function figures(values) {
  if (!values) return "—";
  const [plan, actual, tolerance] = values;
  return `план ${amount(plan)}, факт ${amount(actual)}, допуск ${amount(tolerance)}%`;
}

export function previewLines(b) {
  if (b.excluded_before || b.excluded_after) {
    return [`Ошибки или дубли в бюджете. Исключено строк ${b.excluded_before} → ${b.excluded_after}. Сравнение сумм недоступно.`];
  }
  const lines = [
    `Сопоставлено ${b.matched} · Изменено ${b.changed} · Добавлено ${b.added} · Пропало ${b.removed}`,
    `Новых нарушений допуска ${b.new_breaches} · Вернулись в допуск ${b.cleared}`,
  ];
  if (b.removed) lines.push("Исчезновение статьи не закрывает инцидент. Проверь полноту выгрузки.");
  if (b.groups.length) {
    lines.push(`Изменения по сопоставленным статьям · показано групп ${b.groups.length} из ${b.total_groups}`);
    for (const g of b.groups) {
      lines.push(`${g.month} · ${kind[g.kind]} · ${g.currency} · план ${amount(g.plan_delta, true)} · факт ${amount(g.actual_delta, true)}`);
    }
  }
  if (b.examples.length) lines.push("Примеры по статьям");
  for (const row of b.examples) {
    lines.push(`${action[row.action]} · ${row.month} · ${row.department} / ${row.item} · ${kind[row.kind]} · ${row.currency}\n${figures(row.before)} → ${figures(row.after)}`);
  }
  return lines;
}

export function confirmPreview(dialog, canRepair = false) {
  dialog.returnValue = "";
  return new Promise(resolve => {
    dialog.addEventListener("close", () => resolve(canRepair && dialog.returnValue === "repair" ? "repair" : dialog.returnValue === "replace"), { once: true });
    dialog.showModal();
  });
}

export function currencyOffer(repair) {
  const basis = repair.basis === "default"
    ? "В денежных заголовках нет валюты. Предлагается RUB по умолчанию. Сверь валюту с выпиской."
    : "Валюта определена по заголовкам денежных колонок.";
  return {
    button: `Заполнить ${repair.currency} и заменить`,
    explanation: `${basis} Пустых ячеек в колонке валюты · ${repair.filled}. Будет указан код ${repair.currency} без конвертации сумм. Заполненные значения сохранятся.`,
  };
}

export function calculationLines(estimate) {
  const lines=[estimate.day+" · "+estimate.summary];
  if (estimate.incomplete||estimate.status==="unknown") {
    lines.push("Недостаточно данных. Пропуски не закроют прежнее расхождение.");
    if (estimate.differences) lines.push("Обнаружено расхождений в доступной части — "+estimate.differences+".");
  } else if (estimate.regulatory) {
    lines.push(estimate.status==="pass" ? "Условие выполнено." :
      estimate.status==="review" ? "Требуется сверка с источником." : "Обнаружено отклонение от выбранного условия.");
  } else {
    lines.push("Расхождений после пересчёта — "+estimate.differences+".");
  }
  lines.push(estimate.detail,"Статус инцидента изменится только по результатам повторной проверки после замены.");
  return lines;
}

export async function showPreview(profile, file, preview) {
  const dialog = document.getElementById("file-preview");
  const content = dialog.querySelector("section");
  function add(tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    content.append(node);
  }
  add("p", `${profile.project} · ${profile.label} → ${file.name}`);
  if (preview.internal?.length) {
    add("h3","Прогноз после замены");
    for (const estimate of preview.internal) {
      for (const line of calculationLines(estimate)) add("p",line);
    }
  }
  for (const sheet of preview.sheets) {
    add("h3", `${sheet.table} · строк ${sheet.before} → ${sheet.after}`);
    if (sheet.journal) {
      for (const line of journalLines(sheet.journal)) add("p", line);
    } else if (sheet.cashflow) {
      for (const line of cashflowLines(sheet.cashflow)) add("p", line);
    } else if (sheet.debt) {
      for (const line of debtLines(sheet.debt)) add("p", line);
    } else if (sheet.budget || sheet.sales) {
      const lines = sheet.sales ? salesLines(sheet.sales) : previewLines(sheet.budget);
      for (const line of lines) add("p", line);
    } else {
      add("p", "Для этого листа сравнили только структуру и число строк.");
    }
    const options = repairOptions(sheet);
    if (options.length) add("strong", "Как исправить");
    for (const option of options) add("p", option);
  }
  const button = dialog.querySelector('[value="repair"]');
  const replace = dialog.querySelector('[value="replace"]');
  const repair = preview.repair;
  if (repair) {
    add("h3", "Предлагаемое исправление · " + repair.table);
    const fixed = repair.result.sheets.find(s => s.table === repair.table);
    if (repair.strategy === "cashflow_currency") {
      const offer = currencyOffer(repair);
      button.textContent = offer.button;
      add("p", offer.explanation);
    } else {
      button.textContent = "Убрать повторы и заменить";
      add("p", `Удалить повторные строки · ${repair.removed}. Совпадают все импортированные поля. Останется по одной копии. Исходный файл на компьютере сохранится.`);
      for (const e of repair.examples) add("p", `Документ ${e.document} · строка ${e.line} · убрать ${e.removed}`);
    }
    add("strong", "После исправления · строк " + fixed.after);
    const details = fixed.cashflow ? cashflowLines(fixed.cashflow) : journalLines(fixed.journal);
    for (const line of details) add("p", line);
  }
  button.hidden = !repair;
  replace.textContent = repair ? "Заменить без исправления" : "Заменить файл";
  replace.className = repair ? "secondary" : "primary";
  try {
    return await confirmPreview(dialog, Boolean(repair));
  } finally {
    button.hidden = true;
    content.replaceChildren();
  }
}

export function salesLines(s) {
  if (s.errors_before || s.errors_after) {
    return [`Нарушений в отчёте о продажах ${s.errors_before} → ${s.errors_after}. Сравнение сумм недоступно.`];
  }
  const lines = [`Группы продукции за месяц · сопоставлено ${s.matched} · добавлено ${s.added} · пропало ${s.removed}`];
  if (!s.total_groups) return [...lines, "Показатели продаж не изменились."];
  lines.push(`Только по общим группам · показано изменений по месяцам и валютам ${s.groups.length} из ${s.total_groups}`);
  const percent = value => value == null ? "—" : amount(value) + "%";
  for (const g of s.groups) {
    const title = g.month + " · " + g.currency;
    lines.push(g.profit_delta == null ? title + " · Нет общих групп" :
      `${title} · выручка ${amount(g.revenue_delta, true)} · валовая прибыль ${amount(g.profit_delta, true)} · маржа ${percent(g.margin_before)} → ${percent(g.margin_after)}`);
    if (g.drivers.length) lines.push("Вклад в изменение прибыли · " + g.drivers.map(d => d.name + " " + amount(d.change, true)).join(" · "));
    if (g.removed.length) lines.push("Пропали, например · " + g.removed.join(", "));
    if (g.added.length) lines.push("Добавились, например · " + g.added.join(", "));
  }
  return lines;
}

export function debtLines(d) {
  if (d.excluded_before || d.excluded_after) {
    return [`Ошибки или дубли в реестре. Исключено строк ${d.excluded_before} → ${d.excluded_after}. Сравнение сумм недоступно.`];
  }
  const lines = [];
  for (const [label, dates] of [["Новые срезы", d.added_dates], ["Пропавшие срезы", d.removed_dates]]) {
    if (dates.length) lines.push(`${label} · ${dates.length} · ${dates.slice(-6).reverse().join(", ")}${dates.length > 6 ? " …" : ""}`);
  }
  if (!d.shared_dates) return [...lines, "Нет общих дат. Остатки и просрочку сравнить нельзя."];
  lines.push(`Общих дат ${d.shared_dates} · сопоставлено обязательств ${d.matched} · добавлено ${d.added} · пропало ${d.removed}`);
  if (d.removed) lines.push("Отсутствие обязательства в выгрузке не подтверждает погашение.");
  if (!d.total_groups) return [...lines, "На общих датах задолженность не изменилась."];
  lines.push(`Изменения по сопоставленным обязательствам · показано групп ${d.groups.length} из ${d.total_groups}`);
  for (const g of d.groups) {
    const title = g.date + " · " + (g.kind === "receivable" ? "Дебиторская" : "Кредиторская") + " · " + g.currency;
    lines.push(title + ` · добавлено ${g.added} · пропало ${g.removed}`);
    lines.push(g.balance_delta == null ? "Нет общих обязательств" :
      `Остаток ${amount(g.balance_delta, true)} · просрочка ${amount(g.overdue_delta, true)} · изменено сроков ${g.due_changes}`);
    for (const row of g.examples) {
      lines.push(`${row.counterparty} · ${row.obligation}\nСрок ${row.due_before} → ${row.due_after} · остаток ${amount(row.balance_before)} → ${amount(row.balance_after)}`);
    }
  }
  return lines;
}

export function cashflowLines(d) {
  if (d.errors_before || d.errors_after) {
    const labels = {balance:"Расхождение остатков", incomplete:"Неполные остатки",
      inputs:"Некорректная дата или сумма", currency:"Валюта не заполнена или противоречит данным",
      overlap:"Дневные строки и итог за тот же месяц"};
    const lines = [`Нарушения в ДДС · ${d.errors_before} → ${d.errors_after}. Сравнение сумм недоступно.`];
    for (const [code, title] of Object.entries(labels)) {
      const before = d.reasons_before?.[code] ?? 0;
      const after = d.reasons_after?.[code] ?? 0;
      if (before || after) lines.push(`${title} · ${before} → ${after}`);
    }
    return lines;
  }
  const lines = [];
  for (const [label, periods, count] of [["Новые периоды", d.added, d.added_count], ["Пропавшие периоды", d.removed, d.removed_count]]) {
    if (periods.length) lines.push(`${label} · ${count} · ${periods.join(", ")}${count > periods.length ? " …" : ""}`);
  }
  if (!d.matched) return [...lines, "Нет общих периодов в одной валюте. Суммы не сравнивались."];
  lines.push(`Совпадений по периоду и валюте · ${d.matched}. Новые и пропавшие периоды исключены из расчёта.`);
  if (!d.total_groups) return [...lines, "На общих периодах обороты и число строк не изменились."];
  const movement = g => `${g.currency} · поступления ${amount(g.inflow_delta, true)} · выплаты ${amount(g.outflow_delta, true)} · чистый поток ${amount(g.net_delta, true)}`;
  for (const g of d.totals) lines.push("Итого · " + movement(g));
  if (d.currency_count > d.totals.length) lines.push(`Показано валют ${d.totals.length} из ${d.currency_count}`);
  lines.push(`Изменения по периодам · показано ${d.groups.length} из ${d.total_groups}`);
  for (const g of d.groups) lines.push(`${g.period} · ${movement(g)} · строк ${g.rows_before} → ${g.rows_after}`);
  return lines;
}

function postingText(e) {
  const count = e.count > 1 ? " × " + e.count : "";
  return `Дт ${e.debit_account} (${amount(e.debit)}) · Кт ${e.credit_account} (${amount(e.credit)})${count}`;
}

export function journalLines(d) {
  if (d.errors_before || d.errors_after) {
    const labels = {journal_currency:"Валюта суммы не совпадает с заголовком", journal_row_inputs:"Ошибки в проводках", journal_duplicate_line:"Повтор номера строки",
      journal_balance:"Дебет и кредит расходятся", missing_document:"Не заполнен номер документа"};
    const lines = ["Сравнение оборотов недоступно. Проверь журнал."];
    for (const [code, label] of Object.entries(labels)) {
      const a = d.errors_before[code] ?? 0, b = d.errors_after[code] ?? 0;
      if (a || b) lines.push(`${label} · ${a} → ${b}`);
    }
    if (d.conflict_count) {
      const field = {debit_account:"счёт дебета", credit_account:"счёт кредита", debit:"сумма Дт", credit:"сумма Кт"};
      lines.push(`Повторяющиеся номера · показано ${d.conflicts.length} из ${d.conflict_count}`);
      if (d.manual_review) lines.push("Сверь номера вручную с первичным документом. Удаление строк недоступно.");
      for (const c of d.conflicts) {
        lines.push([c.date, c.currency, "Документ " + c.document, "строка " + c.line].filter(Boolean).join(" · "));
        if (c.missing_lines.length) {
          const missing = c.missing_lines.map(n => n || "без номера").join(", ");
          lines.push("В предыдущей версии были номера, которых сейчас нет · " + missing +
            (c.missing_count > c.missing_lines.length ? " …" : ""));
        }
        if (c.differences.length) lines.push("Различия · " + c.differences.map(name => field[name]).join(", "));
        for (const entry of c.postings) lines.push(postingText(entry));
        if (c.variant_count > c.postings.length) lines.push(`Всего вариантов проводки · ${c.variant_count}`);
      }
    }
    return lines;
  }
  if (d.basis === "unavailable") return ["Нет номера документа и даты. Добавь дату проводки для сравнения по парам счетов."];
  const documents = d.basis === "documents";
  const lines = [];
  if (!documents) lines.push("Нет номера документа. Сравниваются только обороты по парам счетов на общие даты.");
  if (!d.dated) lines.push("Нет даты. Документы сопоставлены по номеру и валюте.");
  for (const [label, dates, count] of [["Новые даты", d.added_dates, d.added_date_count],
    ["Пропавшие даты", d.removed_dates, d.removed_date_count]]) {
    if (dates.length) lines.push(`${label} · ${count} · ${dates.join(", ")}${count > dates.length ? " …" : ""}`);
  }
  if (d.dated && d.shared_dates === 0) return [...lines, "Нет общих дат. Обороты не сравнивались."];
  lines.push(`${documents ? "Документы" : "Пары счетов"} · сопоставлено ${d.matched} · изменено ${d.changed} · добавлено ${d.added} · пропало ${d.removed}`);
  if (d.groups.length) lines.push(`Показано изменений ${d.groups.length} из ${d.changed + d.added + d.removed}`);
  for (const g of d.groups) {
    const title = documents ? "Документ " + g.document : `Дт ${g.debit_account} / Кт ${g.credit_account}`;
    const value = n => n == null ? "—" : amount(n);
    const delta = g.delta == null ? (g.action === "added" ? "добавлено" : "пропало") : "изменение " + amount(g.delta, true);
    lines.push([g.date, title, g.currency].filter(Boolean).join(" · ") +
      `\nОборот ${value(g.turnover_before)} → ${value(g.turnover_after)} · ${delta}`);
    if (!documents) continue;
    for (const [label, entries] of [["Было", g.before], ["Стало", g.after]]) {
      for (const e of entries) {
        const line = e.line ? " · строка " + e.line : "";
        lines.push(`${label}${line} · ${postingText(e)}`);
      }
    }
  }
  return lines;
}

export function repairOptions(sheet) {
  const hints = [];
  const j = sheet.journal?.errors_after ?? {};
  if (j.journal_duplicate_line) hints.push("Сверь номер строки с первичным документом. Исключи повтор выгрузки или восстанови правильный номер у разных проводок.");
  if (j.journal_balance) hints.push("Сопоставь дебет и кредит с первичным документом. Восстанови пропущенную проводку или исправь неверную сторону.");
  if (j.journal_row_inputs || j.missing_document) hints.push("Проверь номер документа, дату, счета и сумму. Повтори выгрузку из учётной системы.");
  if (j.journal_currency) hints.push("Сверь валюту документа с заголовком. Исправь код в строке или заголовке без пересчёта сумм, если ошибка только в подписи.");
  const c = sheet.cashflow?.reasons_after ?? {};
  if (c.balance || c.incomplete) hints.push("Сверь остатки и движения с выпиской. Восстанови пропущенный платёж или исправь остаток по данным выписки.");
  if (c.overlap) hints.push("Оставь дневные движения или месячный итог за период, чтобы исключить повторный учёт.");
  if (c.inputs || c.currency) hints.push("Проверь даты, суммы и коды валют по выписке. Для отрицательных выплат используй колонку «Сумма ДДС» со знаком.");
  if (sheet.sales?.errors_after) hints.push("Сверь выручку и себестоимость по группе за месяц. Проверь повторы и расчёт валовой прибыли.");
  if (sheet.budget?.excluded_after) hints.push("Сверь месяц, ЦФО и статью. Удали подтверждённые повторы или собери детализацию в итог статьи.");
  if (sheet.debt?.excluded_after) hints.push("Сверь номер обязательства, срок и остаток с реестром. Проверь, не выгружен ли один долг дважды.");
  return hints;
}
