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

export function confirmPreview(dialog) {
  dialog.returnValue = "";
  return new Promise(resolve => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "replace"), { once: true });
    dialog.showModal();
  });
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
  for (const sheet of preview.sheets) {
    add("h3", `${sheet.table} · строк ${sheet.before} → ${sheet.after}`);
    if (sheet.budget) {
      for (const line of previewLines(sheet.budget)) add("p", line);
    } else {
      add("p", "Для этого листа сравнили только структуру и число строк.");
    }
  }
  try {
    return await confirmPreview(dialog);
  } finally {
    content.replaceChildren();
  }
}
