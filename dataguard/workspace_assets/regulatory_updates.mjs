import { sourceURL } from "./discovery.mjs";

const names={basel:"Basel",cbr:"Банк России",minfin:"Минфин"};
const states={idle:"Пока нет обновлений",offline:"Сеть отключена",queued:"В очереди",running:"Проверяем источники",
  complete:"Списки проверены",partial:"Проверено частично",failed:"Проверка прервана",
  ok:"Список проверен",unavailable:"Источник недоступен"};
const verbs={prepare:"Подготовил",approve:"Утвердил",reject:"Отклонил",acknowledge:"Проверил без выпуска"};
const changes={first:"Впервые в архиве",added:"Новый фрагмент",modified:"Текст изменился",
  edition:"Новая редакция документа",carried:"Перенесено на повторную сверку",
  recheck:"Формулировка изменилась",missing:"Фрагмент не найден в новой версии"};
const links={approved:"Утверждено по этому источнику",clause:"Тот же пункт",dependency:"Связанный пункт",
  document:"Тот же документ",metric:"Совпадает код показателя"};
const fields=[
  ["title","Название правила",160],["scope","Периметр · код для scope",48],["field","Поле показателя",63],
  ["op","Условие",["≥","≤",">","<","="]],["value","Порог",28],
  ["unit","Единица для unit",["pct","days","count","rub","ratio"]],
  ["valid_from","Действует с","date"],["valid_to","Действует до, не включая дату","date"],
  ["review","Применимость, исключения и ограничения",600]
];

export function setupUpdates({view, api, monitorTime}) {
  const el=id=>view.getElementById("publication-"+id);
  const panel=el("panel"), admin=el("admin"), queue=el("queue"), status=el("status"), note=el("note");
  const filter=el("filter"), authority=el("authority"), more=el("more"), results=el("results");
  let session=0, reads=0, listings=0, searches=0, cursor=null, signature="", rendered=false;
  function add(parent,kind,text="",cls=""){
    const child=view.createElement(kind);
    child.textContent=text; child.className=cls; parent.append(child);
    return child;
  }
  function button(parent,label,cls="secondary"){
    const b=add(parent,"button",label,cls);
    b.type="button";return b;
  }
  function reference(parent,source){
    const href=sourceURL(source);
    const title=names[source.authority]+" · "+source.document+" · "+source.clause;
    if(!href){add(parent,"strong",title);return;}
    const link=add(parent,"a",title+" ↗");
    link.target="_blank";link.rel="noopener noreferrer";link.href=href;
  }
  function resetAdmin(){
    listings++;rendered=false;cursor=null;admin.hidden=true;
    filter.value="pending";authority.value="";
    queue.replaceChildren();more.hidden=true;note.textContent="";
  }
  function clear(){
    session++;reads++;searches++;signature="";
    panel.hidden=true;panel.open=false;status.textContent="";
    el("query").value="";el("feeds").replaceChildren();results.replaceChildren();resetAdmin();
  }
  function showFeed(feed){
    const block=add(el("feeds"),"section","","publication-feed");
    add(block,"strong",names[feed.authority]);
    add(block,"span",states[feed.state]);
    if(feed.checked){
      const size=feed.authority==="basel"?"Глав в списке":"Записей на первой странице";
      if(feed.state!=="unavailable"){
        add(block,"small",size+" — "+feed.size+".");
        add(block,"small","За запуск проверено "+feed.sampled+", добавлено версий — "+feed.indexed+".");
      }
      if(feed.errors && feed.state==="partial")add(block,"small","Не удалось обработать — "+feed.errors+".");
      if(feed.backlog)add(block,"small","Ожидают обработки — "+feed.backlog+".");
      add(block,"small","Последняя попытка · "+monitorTime(feed.checked));
      if(feed.state!=="ok")add(block,"small",feed.last_ok?"Успешная проверка · "+monitorTime(feed.last_ok):
        "Успешных проверок пока нет.");
    }
  }
  async function refresh(){
    const id=++reads;
    try{
      const data=await api("rules/updates");
      if(id!==reads)return;
      panel.hidden=false;
      const serial=JSON.stringify(data);
      if(signature===serial)return;
      signature=serial;
      status.textContent=states[data.state]+(data.admin?" · На согласовании "+data.pending:"");
      el("feeds").replaceChildren();
      for(const row of data.feeds)showFeed(row);
      if(!data.admin)resetAdmin();
      else {
        admin.hidden=false;
        if(panel.open && (!rendered || !queue.children.length && data.pending && filter.value==="pending"))await list();
        else if(rendered && panel.open)note.textContent="Данные обновились. Обновите список после сохранения правок.";
      }
    } catch {
      if(id===reads){signature="";status.textContent="Статус проверки недоступен";resetAdmin();}
    }
  }
  function render(row){
    const box=add(queue,"details","","publication-item");
    const s=row.source, headline=add(box,"summary");
    add(headline,"strong",names[s.authority]+" · "+s.document+" · "+s.clause);
    add(headline,"span",row.draft?.expression||(s.advisory?changes[s.change]:
        s.quote.slice(0,125)+(s.quote.length>125?"…":"")));
    if(s.change)add(box,"p",changes[s.change],"hint");
    if(s.before){
      add(box,"strong","Ранее в архиве");
      add(box,"blockquote",s.before.quote,"publication-before");
      add(box,"small","SHA-256 "+s.before.digest);
      add(box,"p",s.quote?"В новой версии":"В новой версии по прежнему адресу текст не найден.");
    }
    reference(box,s);
    if(s.quote)add(box,"blockquote",s.quote);
    add(box,"small","Версия "+s.version.slice(0,12)+" · SHA-256 "+s.digest+
      (row.stamp?" · Дата в реестре "+row.stamp:"")+" · Получено "+monitorTime(row.created));
    if(row.previous)add(box,"p","Предыдущая версия документа · "+row.previous.slice(0,12));
    if(row.affected?.total){
      const affected=add(box,"details","","publication-impact");
      add(affected,"summary","Связанные проверки · "+row.affected.total);
      add(affected,"p","Проверьте основание связи и периметр. Совпадение кода само по себе не подтверждает применимость.");
      const list=add(affected,"ul");
      for(const rule of row.affected.rules)add(list,"li",links[rule.match]+" · "+rule.title+" · "+rule.clause+" · "+rule.key);
      if(row.affected.total>row.affected.rules.length)add(affected,"p","Показаны первые "+row.affected.rules.length+".");
    }
    for(const action of row.actions){
      add(box,"p",verbs[action.action]+" · администратор №"+action.admin_id+" · "+monitorTime(action.recorded)+
        (action.note?" · "+action.note:""),"hint");
    }
    if(row.status!=="pending"){
      if(row.draft)showDraft(box,row.draft);
      return;
    }
    if(row.blocked&&!s.advisory)add(box,"p","Требуется повторная сверка оригинала. Публикация временно недоступна.");
    const form=add(box,"form","","publication-form");
    add(form,"p",s.advisory?
      "Сверьте обе редакции. Исчезновение текста не подтверждает отмену нормы. Проверка этого уведомления не меняет каталог.":
      "Проверьте фрагмент в контексте. Автоматически заполненные поля — подсказки. Утверждение добавляет условие в общий каталог. Действующие проверки сохраняют свои версии.","hint");
    const controls=add(form,"div","","publication-grid"), inputs={};
    const defaults=row.draft?.condition||row.suggestion;
    for(const [key,title,kind] of s.advisory?[]:fields){
      const label=add(controls,"label",title), select=Array.isArray(kind);
      const input=add(label,select?"select":key==="review"?"textarea":"input");
      inputs[key]=input;
      if(select){
        for(const v of ["",...kind])add(input,"option",v||"Выберите").value=v;
      }else if(kind==="date")input.type=kind;
      else input.maxLength=kind;
      if(key==="scope")input.placeholder="Например, universal";
      input.required=true;input.name=key;input.value=defaults[key]||"";
      input.disabled=row.blocked;
    }
    const save=button(form,"Подготовить условие");
    save.type="submit";save.disabled=row.blocked;
    const comparison=add(form,"div","","publication-preview");
    const comment=add(form,"label","Комментарий к решению");
    const reason=add(comment,"input");reason.maxLength=400;
    const check=add(form,"label","","publication-check"), verified=add(check,"input");
    verified.type="checkbox";
    add(check,"span","Источник, условия и применимость решения проверены");
    const actions=add(form,"div","","actions");
    const approve=button(actions,"Утвердить для каталога","primary");
    const reject=button(actions,s.advisory?"Проверено без выпуска":"Отклонить");
    if(s.advisory)controls.hidden=save.hidden=approve.hidden=true;
    const response=add(form,"p","","hint");response.setAttribute("role","status");
    let ready=Boolean(row.draft), working=false;
    const generation=listings;
    function control(){
      save.disabled=working||row.blocked||!!s.advisory;
      approve.disabled=working||row.blocked||!verified.checked||!ready||!!s.advisory;
      reject.disabled=working||!verified.checked;
      verified.disabled=working;reason.disabled=working;
      for(const input of Object.values(inputs))input.disabled=working||row.blocked;
    }
    for(const input of Object.values(inputs))input.oninput=()=>{
      ready=false;verified.checked=false;comparison.replaceChildren();response.textContent="";control();
    };
    verified.onchange=control;
    if(ready)showDraft(comparison,row.draft);
    control();
    async function send(action, extras){
      if(working||generation!==listings||admin.hidden)return;
      working=true;control();response.textContent="Сохраняю…";
      try{
        const data=await api("rules/approvals/"+action,{id:row.id,revision:row.revision,...extras});
        if(generation!==listings)return;
        if(action==="prepare"){
          row.revision=data.revision;
          ready=true;verified.checked=false;comparison.replaceChildren();showDraft(comparison,data.draft);
          response.textContent="Условие сохранено для проверки и ещё не опубликовано.";
        } else {
          const s=session;
          box.remove();
          await refresh();
          if(s===session&&!admin.hidden)note.textContent=data.status==="acknowledged"?
            "Проверка зафиксирована. Каталог сохранён без изменений.":data.status==="approved"?
            "Правило опубликовано в каталоге. Владелец витрины может выбрать его для мониторинга.":"Предложение отклонено.";
        }
      }catch(e){if(generation===listings)response.textContent=e.message;}
      finally{working=false;control();}
    }
    form.onsubmit=e=>{
      e.preventDefault();
      if(save.disabled||!form.reportValidity())return;
      return send("prepare",{condition:Object.fromEntries(Object.entries(inputs).map(([k,v])=>[k,v.value.trim()]))});
    };
    approve.onclick=()=>{if(!approve.disabled)return send("decide",{decision:"approve",reviewed:true,note:reason.value});};
    reject.onclick=()=>{if(!reject.disabled)return send("decide",{
      decision:s.advisory?"acknowledge":"reject",reviewed:true,note:reason.value});};
  }
  function showDraft(box,draft){
    const d=draft.condition;
    add(box,"strong",d.title+" · "+draft.expression);
    add(box,"p","scope = "+d.scope+" · unit = "+d.unit+" · с "+d.valid_from+" до "+d.valid_to+" (не включая)");
    add(box,"p",d.review);
    const before=draft.previous;
    if(before)add(box,"p","Предыдущая редакция · "+before.expression+" · "+before.document+
      " · "+before.clause+". С "+d.valid_from+" потребуется подтверждение замены на витрине.");
  }
  async function list(append=false){
    if(admin.hidden||!panel.open)return;
    const id=append?listings:++listings;
    if(!append){queue.replaceChildren();cursor=null;}
    more.hidden=true;note.textContent="Загружаю предложения…";
    const params=new URLSearchParams({status:filter.value});
    if(authority.value)params.set("authority",authority.value);
    if(cursor)params.set("before",cursor);
    try{
      const page=await api("rules/approvals?"+params.toString());
      if(id!==listings)return;
      rendered=true;
      for(const row of page.items)render(row);
      cursor=page.before;more.hidden=!cursor;
      note.textContent=queue.children.length?"":"В этой группе нет предложений.";
    }catch(e){if(id===listings)note.textContent=e.message;}
  }
  panel.ontoggle=()=>{if(panel.open&&!admin.hidden&&!rendered)return list();};
  filter.onchange=authority.onchange=el("reload").onclick=()=>list();
  more.onclick=()=>list(true);
  el("search").onsubmit=async e=>{
    e.preventDefault();
    const id=++searches;
    results.replaceChildren();
    try{
      const rows=await api("rules/updates/search",{query:el("query").value.trim()});
      if(id!==searches)return;
      if(!rows.length)add(results,"p","В проверенных версиях совпадений пока нет.");
      for(const row of rows){
        const part=add(results,"article");
        reference(part,row);add(part,"p",row.excerpt);
      }
    }catch(err){if(id===searches)add(results,"p",err.message);}
  };
  clear();
  return {clear,refresh};
}
