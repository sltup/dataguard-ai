function isPage(item) {
  return item.locator==="page" || (item.locator==="supplement" && /\.pdf$/i.test(item.url));
}

export function referenceLabel(item) {
  const name = {cbr:"ЦБ РФ",minfin:"Минфин",fns:"ФНС",basel:"Ориентир Basel"}[item.authority];
  const place = isPage(item) ? "с. " : {paragraph:"фрагмент главы ",text:"фрагмент ",worksheet:"фрагмент таблицы ",
    supplement:"фрагмент ",annex:"фрагмент приложения ",ocr:"OCR · с. "}[item.locator] || "с. ";
  return name + " · " + item.document + " · " + place + item.page;
}

export function sourceURL(item) {
  try {
    const url = new URL(item.url);
    if (url.protocol !== "https:" || url.username || url.password ||
        !["cbr.ru","www.cbr.ru","minfin.gov.ru","www.bis.org","legalacts.ru"].includes(url.host)) return null;
    if ((isPage(item) || (item.locator === "ocr" && !/\.zip$/i.test(url.pathname)))
        && Number.isSafeInteger(item.page)) url.hash = "page=" + item.page;
    return url.href;
  } catch {
    return null;
  }
}

const labels={source:"Сам документ",mention:"Упоминание",alternative:"Возможное прочтение",
  text:"По тексту",example:"Пример или образец"};

export function searchVerdict(result) {
  if (result.agent==="unavailable") return "Локальная модель недоступна. Ниже результаты поиска без её оценки.";
  if (result.agent==="invalid") return "Ответ модели не прошёл проверку. Выбор оставлен открытым.";
  if (result.decision==="none") return "Нет подходящего свойства в каталоге.";
  const first=result.items.find(x=>x.id===result.suggestion);
  if (!first) return "Не знаю, какое свойство подходит. Сверьте варианты.";
  return "Наиболее близкое свойство · "+first.title;
}

function append(view,parent,tag,text) {
  const part=view.createElement(tag);
  if (text) part.textContent=text;
  parent.append(part);
  return part;
}

function parallelText(view,row,entry,load,active) {
  const details=append(view,row,"details");
  details.className="parallel-source";
  const lang=entry.authority==="basel"?"en":"ru";
  append(view,details,"summary",lang==="ru"?"Оригинал и перевод на английский":"Оригинал и перевод на русский");
  const panel=append(view,details,"div");
  panel.setAttribute("aria-live","polite");
  let busy=false,ready=false;
  details.addEventListener("toggle",async()=>{
    if (!details.open || !active() || busy || ready) return;
    busy=true;
    panel.replaceChildren();
    append(view,panel,"small","Открываю локальную копию…");
    try {
      const answer=await load({key:entry.parallel_key});
      if (!active()) return;
      if (answer.digest!==entry.digest || answer.page!==entry.page || answer.review_only!==true ||
          answer.source!==lang || answer.target!==(lang==="ru"?"en":"ru")) throw new Error();
      panel.replaceChildren();
      if (answer.status!=="translated") {
        append(view,panel,"p","Нет проверенной копии. Используйте оригинал. Для повтора откройте этот блок ещё раз.");
        return;
      }
      append(view,panel,"small","Машинный перевод для поиска. Условия и числа сверяйте по оригиналу.");
      for (const pair of answer.segments) {
        const block=append(view,panel,"div");
        block.className="parallel-pair";
        const source=append(view,block,"p",pair.original);
        const translation=append(view,block,"p",pair.translation);
        source.lang=answer.source;
        translation.lang=answer.target;
      }
      ready=true;
    } catch {
      if (!active()) return;
      panel.replaceChildren();
      append(view,panel,"p","Не удалось открыть перевод этой редакции. Повторите поиск.");
    } finally { busy=false; }
  });
}

// Every row in this panel is read-only. Only the separate rule editor can link a verified ID.
export function reviewPanel(view,parent,data,request,fetchPage,active,parallel) {
  const details=append(view,parent,"details");
  details.className="discovery";
  const title=append(view,details,"summary","Поиск по архиву · "+data.total+" фрагм.");
  details.open=data.total>0;
  const content=append(view,details,"div");
  let version=0;
  async function load(offset,category) {
    if (!active()) return;
    const id=++version;
    title.textContent="Ищу в локальном архиве…";
    try {
      const result=await fetchPage({...request,limit:5,offset,category});
      if (id===version && active()) draw(result,category);
    } catch {
      if (id===version && active()) title.textContent="Не удалось обновить выдачу. Повторите поиск.";
    }
  }
  function draw(result,category) {
    content.replaceChildren();
    title.textContent="Поиск по архиву · "+result.total+" фрагм.";
    if (result.partial) append(view,content,"p","Индекс загружен не полностью. Часть источников может отсутствовать.");
    const filters=append(view,content,"div");
    filters.className="discovery-controls";
    function button(container,text,selected,action) {
      const node=append(view,container,"button",text);
      node.type="button";
      node.className="secondary";
      node.disabled=selected;
      node.setAttribute("aria-pressed",String(selected));
      node.addEventListener("click",action);
    }
    const available=Object.keys(labels).filter(x=>result.counts[x]>0);
    if (available.length>1 && fetchPage) {
      button(filters,"Все",!category,()=>load(0,null));
      for (const key of available) button(filters,labels[key]+" · "+result.counts[key],category===key,()=>load(0,key));
    }
    if (!result.items.length) append(view,content,"p","В доступных текстах совпадений не найдено.");
    else append(view,content,"p","Для ручной сверки. Проверьте первоисточник, редакцию и контекст.");
    for (const entry of result.items) {
      const row=append(view,content,"article");
      const badge=append(view,row,"strong",labels[entry.match]||"Уточнить");
      badge.className="discovery-tag "+(entry.match==="source"?"primary-source":"");
      append(view,row,"div",referenceLabel(entry));
      if (entry.via_translation) append(view,row,"small","Совпадение в переводе");
      if (entry.quality==="review") append(view,row,"small",entry.locator==="annex"?
        "Вложение · сверьте исходный файл и границы документа":"Сомнительное распознавание текста");
      append(view,row,"p",entry.text);
      if (parallel && entry.parallel_key && entry.quality!=="review") {
        const stamp=version;
        parallelText(view,row,entry,parallel,()=>active() && stamp===version);
      }
      const href=sourceURL(entry);
      if (href) {
        const link=append(view,row,"a","Сверить источник ↗");
        link.href=href;
        link.target="_blank";
        link.rel="noopener noreferrer";
      }
    }
    if (!fetchPage || !result.total) return;
    const pages=append(view,content,"div");
    pages.className="discovery-controls";
    const end=result.offset+result.items.length;
    if (result.offset) button(pages,"Назад",false,()=>load(Math.max(result.offset-5,0),category));
    append(view,pages,"small",(result.offset+1)+"–"+end+" из "+result.total);
    if (end<result.total) button(pages,"Дальше",false,()=>load(end,category));
  }
  draw(data,null);
  return details;
}
