import assert from "node:assert/strict";
import { setImmediate } from "node:timers/promises";
import test from "node:test";
import { setupAgentPanel } from "../dataguard/workspace_assets/agent_panel.mjs";

function workspace() {
  const view = new EventTarget();
  class Element extends EventTarget {
    hidden = false;
    disabled = false;
    textContent = "";
    value = "";
    checked = false;
    children = [];
    attributes = new Map();
    setAttribute(name, value) { this.attributes.set(name, value); }
    removeAttribute(name) { this.attributes.delete(name); }
    closest() { return this.hidden ? this : null; }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    focus() { view.activeElement = this; }
    click() { this.dispatchEvent(new Event("click")); }
  }
  const ids = new Map();
  view.getElementById = (id) => {
    if (!ids.has(id)) ids.set(id, new Element());
    return ids.get(id);
  };
  view.createElement = () => new Element();
  const el = view.getElementById;
  const panel = el("workspace-agent");
  panel.hidden = true;
  const form = el("agent-search");
  const question = new Element();
  const project = new Element();
  const model = new Element();
  const sheet = el("agent-sheet");
  form.elements = { question, project, use_model: model, sheet };
  form.reset = () => {
    question.value = project.value = "";
    sheet.value = "";
    model.checked = false;
  };
  const submit = () => form.dispatchEvent(new Event("submit", { cancelable: true }));
  return { view, el, panel, question, project, submit };
}

test("a sheet question sends its exact source, links back and clears private context on logout", async () => {
  const { view, el, question, project, submit } = workspace();
  const opened = [];
  const requests = [];
  const fact = { kind: "sheet", ref: 42, table: "ДДС", project: "Банк", title: "Книга · ДДС", summary: "2 строки" };
  const agent = setupAgentPanel({
    view, openSource: (item) => opened.push(item),
    search: async (data) => {
      requests.push(data);
      return { answer: fact.summary, evidence: [fact] };
    },
  });
  agent.setAccount("owner");
  agent.setSources([{ id: 42, engine: "duckdb", project: "Банк", label: "Книга", sheets: [{ table: "ДДС" }] },
    { id: 87, engine: "postgres", label: "Не читать" }]);
  const sheet = el("agent-sheet");
  assert.equal(sheet.children.length, 2);
  sheet.value = sheet.children[1].value;
  sheet.dispatchEvent(new Event("change"));
  assert.equal(project.value, "Банк");
  question.value = "Сколько строк?";
  submit();
  await setImmediate();
  assert.deepEqual(requests[0], { question: "Сколько строк?", project: "Банк", connection_id: 42, table: "ДДС", use_model: false });
  el("agent-search-results").children[0].children.at(-1).click();
  assert.deepEqual(opened, [fact]);
  agent.setAccount(null);
  assert.equal(sheet.children.length, 1);
  assert.equal(project.value, "");
  assert.equal(el("agent-search-status").textContent, "");
});

test("the launcher opens the panel, and Escape preserves the draft and restores focus", () => {
  const { view, el, panel, question } = workspace();
  const agent = setupAgentPanel({ view, search: async () => ({ evidence: [] }) });
  const launcher = el("agent-launcher");
  agent.setAccount(null);
  assert.equal(launcher.hidden, true);
  launcher.click();
  assert.equal(panel.hidden, true);

  agent.setAccount("analyst");
  assert.equal(launcher.hidden, false);
  launcher.click();
  assert.equal(panel.hidden, false);
  assert.equal(launcher.attributes.get("aria-expanded"), "true");
  assert.equal(view.activeElement, question);
  question.value = "Почему опоздали вклады?";

  const keydown = Object.assign(new Event("keydown", { cancelable: true }), { key: "Escape" });
  view.dispatchEvent(keydown);
  assert.equal(panel.hidden, true);
  assert.equal(view.activeElement, launcher);
  launcher.click();
  assert.equal(question.value, "Почему опоздали вклады?");
});

test("full matches are collapsed text and the external API is a per-question choice", async () => {
  const { view, el, question, submit } = workspace();
  const requests = [];
  const agent = setupAgentPanel({
    loadModels: async () => ({models:[{provider:"external",model:"custom-mini"}]}),
    view, search: async (data) => {
      requests.push(data);
      return { answer: "1 строка", evidence: [{ project: "Мой", title: "Импорт", summary: "1 строка",
        kind: "sheet", ref: 1, table: "Операции", records: [{ "Назначение": "<b>сырой текст</b>" }] }] };
    },
  });
  agent.setAccount("owner");
  await setImmediate();
  el("agent-choice").value = "external/custom-mini";
  el("agent-choice").dispatchEvent(new Event("change"));
  question.value = "Покажи запуски";
  submit();
  await setImmediate();
  assert.equal(requests[0].provider, "external");
  assert.equal(requests[0].model,"custom-mini");
  assert.equal(el("agent-choice").value,"index");
  const card = el("agent-search-results").children[0];
  const details = card.children[1];
  assert.equal(Boolean(details.open), false);
  assert.match(details.children[0].textContent, /строк/);
  assert.match(details.children[1].textContent, /<b>сырой текст<\/b>/);
  submit();
  await setImmediate();
  assert.equal(requests[1].provider, undefined);
});

test("an answer stays on reopen and is cleared when the signed-in user changes", async () => {
  const { view, el, question, project, submit } = workspace();
  const response = {
    answer: "Поступила пустая партиция.",
    evidence: [{ project: "bank", title: "Загрузка", summary: "Поступила пустая партиция.", kind: "run", ref: "run-1" }],
  };
  const requests = [];
  const opened = [];
  const agent = setupAgentPanel({
    view, search: async (data) => { requests.push(data); return response; },
    openSource: (fact) => { opened.push(fact); },
  });
  agent.setAccount("analyst");
  el("agent-launcher").click();
  question.value = "Где отчёт?";
  project.value = "bank";
  submit();
  await setImmediate();
  assert.deepEqual(requests, [{ question: "Где отчёт?", project: "bank", use_model: false }]);
  el("agent-close").click();
  el("agent-launcher").click();
  assert.equal(el("agent-search-status").textContent, response.answer);
  const [card] = el("agent-search-results").children;
  assert.deepEqual(card.children.map((node) => node.textContent), ["bank · Загрузка", "Открыть источник"]);
  card.children[1].click();
  assert.deepEqual(opened, response.evidence);
  agent.setAccount("another");
  assert.equal(question.value, "");
  assert.equal(el("agent-search-status").textContent, "");
  assert.deepEqual(el("agent-search-results").children, []);
});

test("logout aborts a pending search and a late answer cannot reach another account", async () => {
  const { view, el, panel, question, submit } = workspace();
  let finish;
  let signal;
  const agent = setupAgentPanel({ view, search: (data, requestSignal) => {
    signal = requestSignal;
    return new Promise((resolve) => { finish = resolve; });
  } });
  agent.setAccount("first");
  el("agent-launcher").click();
  question.value = "Состояние загрузки";
  submit();
  assert.equal(el("agent-submit").disabled, true);
  agent.setAccount(null);
  assert.equal(signal.aborted, true);
  assert.equal(panel.hidden, true);
  agent.setAccount("second");
  finish({ answer: "Данные первого аккаунта", evidence: [{ title: "Первый" }] });
  await setImmediate();
  assert.equal(el("agent-search-status").textContent, "");
  assert.deepEqual(el("agent-search-results").children, []);
  assert.equal(el("agent-submit").disabled, false);
});

test("incident context replaces an in-flight project search and stays attached on reopen", async () => {
  const { view, el, question, project, submit } = workspace();
  const requests = [];
  let finish;
  const agent = setupAgentPanel({ view, search: (data, signal) => {
    requests.push({ data, signal });
    if (!data.incident_id) return new Promise((resolve) => { finish = resolve; });
    return Promise.resolve({ decision: "unknown", evidence: [] });
  } });
  agent.setAccount("analyst");
  el("agent-launcher").click();
  question.value = "Покажи запуски";
  project.value = "old-project";
  submit();

  const entry = el("ask-incident-agent");
  agent.openIncident({ id: 21, table_name: "Движение денег" }, entry);
  assert.equal(requests[0].signal.aborted, true);
  assert.match(el("agent-context-label").textContent, /21.*Движение денег/);
  assert.equal(el("agent-question-label").textContent, "Вопрос об инциденте");
  submit();
  await setImmediate();
  assert.deepEqual(requests[1].data, { question: "Что произошло?", incident_id: 21, use_model: false });
  finish({ answer: "Устаревший ответ", evidence: [{ title: "Старый проект" }] });
  await setImmediate();
  assert.match(el("agent-search-status").textContent, /Не знаю/);

  el("agent-close").click();
  assert.equal(view.activeElement, entry);
  el("agent-launcher").click();
  assert.equal(el("agent-context").hidden, false);
  el("agent-clear-context").click();
  assert.equal(el("agent-context").hidden, true);
  assert.equal(el("agent-question-label").textContent, "Вопрос по проектам и ETL");
  assert.equal(el("agent-search-status").textContent, "");
  assert.equal(project.value, "");
});

test("regulatory mode binds scope and date to the selected import and clears stale checks", async () => {
  const { view, el, submit } = workspace();
  const requests = [];
  const agent = setupAgentPanel({ view, search: async (body) => {
    requests.push(body);
    return { answer: "Проверка", evidence: ["https://www.cbr.ru/doc", "https://www.cbr.ru.evil.org/"].map(
      url => ({ kind: "regulation", project: "ЦБ", title: "Н6", summary: "23%", clause: "3.2", url })) };
  } });
  agent.setAccount("owner");
  agent.setSources([{ id: 8, engine: "duckdb", project: "Банк", label: "Книга", sheets: [{ table: "Данные" }] }]);
  const scope = el("agent-regulation");
  scope.value = "basic";
  scope.dispatchEvent(new Event("change"));
  assert.equal(el("agent-report-field").hidden, false);
  submit();
  await setImmediate();
  assert.equal(requests.length, 0);
  el("agent-sheet").value = el("agent-sheet").children[1].value;
  el("agent-sheet").dispatchEvent(new Event("change"));
  el("agent-report-date").value = "2026-11-30";
  submit();
  await setImmediate();
  assert.equal(requests[0].regulation, "basic");
  assert.equal(requests[0].report_date, "2026-11-30");
  assert.equal(requests[0].connection_id, 8);
  const hits = el("agent-search-results");
  assert.equal(hits.children[0].children.at(-1).href, "https://www.cbr.ru/doc");
  assert.equal(hits.children[1].children.at(-1).href, undefined);
  scope.value = "library";
  scope.dispatchEvent(new Event("change"));
  assert.equal(hits.children.length, 0);
  submit();
  await setImmediate();
  assert.equal(requests[1].connection_id, undefined);
  agent.setAccount(null);
  assert.equal(scope.value, "");
});

test("CBR publication opens its own local version and the official source", async () => {
  const { view, el, submit } = workspace();
  const sha256 = "a".repeat(64);
  const url = "https://cbr.ru/Crosscut/LawActs/File/42#page=2";
  const agent = setupAgentPanel({ view, search: async () => ({answer:"Акт",
    evidence:[{kind:"publication", title:"112-П", clause:"с. 2", page:2, page_count:42, summary:"Акт",
      cbr_pdf:"42", sha256, url}]}) });
  agent.setAccount("owner");
  const scope = el("agent-regulation");
  scope.value = "library";
  scope.dispatchEvent(new Event("change"));
  el("agent-question").value = "112-П";
  submit();
  await setImmediate();
  assert.match(el("agent-regulation-help").textContent, /стр\. 42/);
  const local = el("agent-search-results").children[0].children.find(x => x.href);
  assert.match(local.textContent, /2 из 42/);
  const links = el("agent-search-results").children[0].children.map(x => x.href).filter(Boolean);
  assert.deepEqual(links, ["/api/agent/cbr/42/" + sha256 + ".pdf#page=2", url]);
});

test("risk and transfer checks display separate read-only review steps", async () => {
  const { view, el, submit } = workspace();
  const agent = setupAgentPanel({ view, search: async () => ({answer:"Два сигнала", evidence:
    ["regulatory_threshold","data_quality"].map((signal, i) => ({
      signal, kind:"regulation", project:"ЦБ", title:"Н6", summary:"1800%",
      next_step: i ? "Сверь проценты" : "Проверь применимость"
    }))}) });
  agent.setAccount("owner");
  const scope = el("agent-regulation");
  scope.value = "library";
  scope.dispatchEvent(new Event("change"));
  el("agent-question").value = "Н6";
  submit();
  await setImmediate();
  const [risk, quality] = el("agent-search-results").children;
  assert.match(risk.children.at(-1).textContent, /Проверь применимость/);
  assert.match(quality.children.at(-1).textContent, /Сверь проценты/);
});

test("product checks bind confirmation to scope, date and sheet and never request an LLM", async () => {
  const { view, el, submit } = workspace();
  const requests = [];
  const agent = setupAgentPanel({ view, search: async body => {
    requests.push(body);
    return { answer: "Проверка", evidence: [] };
  } });
  agent.setAccount("owner");
  agent.setSources([{id:4,engine:"duckdb",label:"Отчёт",sheets:[{table:"Данные"}]}]);
  const scope = el("agent-regulation"), date = el("agent-report-date");
  const confirm = el("agent-product-confirm"), sheet = el("agent-sheet");
  scope.value = "mpl_universal";
  scope.dispatchEvent(new Event("change"));
  assert.equal(date.max,"2026-12-31");
  assert.equal(el("agent-product-example").href,"/api/agent/product-example/mpl_universal.csv");
  assert.match(el("agent-regulation-help").textContent,/part1/);
  sheet.value = sheet.children[1].value;
  sheet.dispatchEvent(new Event("change"));
  date.value = "2026-12-11";
  submit();
  await setImmediate();
  assert.equal(requests.length,0);
  confirm.checked = true;
  el("agent-choice").value = "gemini/gemini-3.1-flash-lite";
  submit();
  await setImmediate();
  assert.equal(requests[0].product_confirmed,true);
  assert.equal(requests[0].provider,undefined);
  assert.equal(requests[0].use_model,false);
  date.dispatchEvent(new Event("input"));
  assert.equal(confirm.checked,false);
  confirm.checked = true;
  scope.value = "payment_days";
  scope.dispatchEvent(new Event("change"));
  assert.equal(confirm.checked,false);
  assert.match(el("agent-regulation-help").textContent,/submitted/);
  assert.equal(el("agent-product-example").href,"/api/agent/product-example/payment_days.csv");
  assert.match(el("agent-product-source").href,/cbr\.ru\/explan\/Psystem/);
  scope.value = "basic";
  scope.dispatchEvent(new Event("change"));
  assert.equal(date.max,"2026-12-18");
  assert.equal(el("agent-product-field").hidden,true);
});

test("Russian critical checks and Basel comparisons have distinct labels and colors", async () => {
  const { view, el, submit } = workspace();
  const agent = setupAgentPanel({ view, search: async () => ({answer:"Итог", evidence:[
    {kind:"regulation",framework:"cbr",severity:"critical",signal:"regulatory_threshold",
      status:"outside",title:"Н6",summary:"Выше порога",url:"https://www.cbr.ru/doc"},
    {kind:"regulation",framework:"basel",severity:"advisory",signal:"benchmark",
      status:"outside",title:"CET1",summary:"Ниже ориентира",url:"https://www.bis.org/doc"}
  ]}) });
  agent.setAccount("owner");
  const scope = el("agent-regulation");
  scope.value = "basel";
  scope.dispatchEvent(new Event("change"));
  assert.match(el("agent-regulation-help").textContent,/ориентир/i);
  scope.value = "library";
  scope.dispatchEvent(new Event("change"));
  el("agent-question").value = "Н6 и CET1";
  submit();
  await setImmediate();
  const [ru, international] = el("agent-search-results").children;
  assert.match(ru.children[0].textContent,/Критично.*ЦБ РФ/);
  assert.equal(ru.attributes.get("data-check"),"outside");
  assert.match(international.children[0].textContent,/Basel/);
  assert.equal(international.attributes.get("data-check"),"advisory");
});

test("model picker explains tradeoffs and never sends an unlisted model", async () => {
  const {view,el,submit,question}=workspace();
  const calls=[];
  const agent=setupAgentPanel({view,loadModels:async()=>({models:[
    {provider:"gemini",model:"gemini-3.1-flash-lite"},{provider:"ollama",model:"local:1b"}]}),
    search:async data=>{calls.push(data);return {answer:"Есть",evidence:[]};}});
  agent.setAccount("owner");
  await setImmediate();
  const select=el("agent-choice");
  assert.equal(select.value,"index");
  assert.match(select.children[1].textContent,/Gemini 3\.1 Flash Lite/);
  question.value="Платежи";
  for(const name of ["gemini/gemini-3.1-flash-lite","ollama/local:1b","external/unknown"]){
    select.value=name;
    select.dispatchEvent(new Event("change"));
    if (name.startsWith("gemini")) {
      assert.equal(el("agent-disclosure").hidden,false);
      assert.match(el("agent-tradeoff").textContent,/квот/);
    }
    submit();
    await setImmediate();
  }
  assert.equal(calls[0].provider,"gemini");
  assert.equal(calls[0].model,"gemini-3.1-flash-lite");
  assert.equal(calls[1].use_model,true);
  assert.equal(calls[2].provider,undefined);
  assert.equal(calls[2].model,undefined);
});

test("the library distinguishes the Ministry of Finance and FNS from CBR", async () => {
  const { view, el, submit } = workspace();
  const url = "https://minfin.gov.ru/common/upload/library/test.pdf";
  const agent = setupAgentPanel({ view, search: async () => ({answer:"Акт",evidence:
    ["minfin","fns"].map(framework=>({framework,kind:"publication",title:"Документ",clause:"редакция",url,summary:"Акт"}))}) });
  agent.setAccount("owner");
  el("agent-regulation").value = "library";
  el("agent-regulation").dispatchEvent(new Event("change"));
  el("agent-question").value = "ФСБУ";
  submit();
  await setImmediate();
  const [a,b]=el("agent-search-results").children;
  assert.match(a.children[0].textContent,/Минфин/);
  assert.match(b.children[0].textContent,/ФНС/);
  assert.equal(a.children.find(node=>node.href)?.href,url);
});

test("reporting library gives examples and avoids repeating the issuer", async () => {
  const {view, el, submit} = workspace();
  const agent = setupAgentPanel({view, search: async () => ({answer:"Итог", evidence:[
    {framework:"minfin", kind:"publication", title:"Минфин России · Приказ № 157н", clause:"редакция", summary:"Итог"}
  ]})});
  agent.setAccount("owner");
  el("agent-regulation").value = "library";
  el("agent-regulation").dispatchEvent(new Event("change"));
  assert.match(el("agent-regulation-help").textContent, /НДС/);
  el("agent-question").value = "Валовая прибыль";
  submit();
  await setImmediate();
  assert.equal(el("agent-search-results").children[0].children[0].textContent, "Минфин России · Приказ № 157н");
});

test("examples are collapsed after the answer, even when no requirement was found", async () => {
  const {view, el, submit} = workspace();
  const agent = setupAgentPanel({view, search: async () => ({decision:"unknown", evidence:[],
    hint:"Найдены только примеры.", examples:[
      {kind:"publication",title:"Минфин",summary:"Условный лимит 999",clause:"п. 5",url:"https://legalacts.ru/doc/one/"},
      {kind:"publication",title:"ФНС",summary:"пример",clause:"п. 2",url:"javascript:alert(1)"}
    ]})});
  agent.setAccount("owner");
  el("agent-regulation").value = "library";
  el("agent-regulation").dispatchEvent(new Event("change"));
  el("agent-question").value = "НДС";
  submit();
  await setImmediate();
  const output = el("agent-search-results");
  assert.equal(output.hidden,false);
  assert.doesNotMatch(el("agent-search-status").textContent,/999/);
  const details = output.children.at(-1).children[0];
  assert.match(details.children[0].textContent,/Примеры из источников/);
  assert.ok(!details.open);
  assert.ok(details.children.some(node=>node.textContent.includes("999")));
  assert.deepEqual(details.children.filter(node=>node.href).map(node=>node.href),["https://legalacts.ru/doc/one/"]);
});

test("guide opens related publications through a fixed local query with coverage", async () => {
  const {view,el,question,submit} = workspace();
  const requests = [];
  el("agent-search").requestSubmit = submit;
  const agent = setupAgentPanel({view, search: async body => {
    requests.push(body);
    const fact = requests.length === 1
      ? {guide:true, number:"590-П", title:"590-П", summary:"Сверьте резерв"}
      : {relation:"letter",target:"590-П",related_count:1,title:"12-У",summary:"Письмо"};
    return {answer:fact.summary, evidence:[{...fact,kind:"publication",framework:"cbr"}]};
  }});
  agent.setAccount("owner");
  el("agent-regulation").value = "library";
  el("agent-regulation").dispatchEvent(new Event("change"));
  question.value = "Объясни 590-П";
  submit();
  await setImmediate();
  const button = el("agent-search-results").children[0].children.find(node=>/Связанные/.test(node.textContent));
  assert.ok(button);
  button.click();
  await setImmediate();
  assert.equal(requests[1].question,"Что связано с 590-П?");
  assert.equal(requests[1].regulation,"library");
  assert.equal(requests[1].provider,undefined);
  assert.match(el("agent-search-status").textContent,/1 из 1/);
  assert.match(el("agent-search-status").textContent,/заголовк/);
  const row = el("agent-search-results").children[0];
  assert.match(row.children[0].textContent,/Письмо.*12-У/);
  const info = row.children[1];
  assert.equal(info.children[0].textContent,"Подробнее");
  assert.equal(info.children[1].textContent,"Письмо");
  assert.ok(!info.open);
});

test("amendment notes link to two pages of the same pinned PDF", async () => {
  const {view,el,question,submit} = workspace();
  const sha256 = "a".repeat(64);
  const reading = {page:2,timing_page:5,change:"Ипотека · п. 3.21",timing:"Сроки отдельно"};
  const fact = {kind:"publication", framework:"cbr", relation:"amendment", target:"590-П",
    related_count:1,title:"6377-У",summary:"Разбор",reading,cbr_pdf:"42",sha256,
    url:"https://cbr.ru/Crosscut/LawActs/File/42"};
  const agent = setupAgentPanel({view,search: async ()=>({answer:"Разбор",evidence:[fact]})});
  agent.setAccount("owner");
  el("agent-regulation").value = "library";
  el("agent-regulation").dispatchEvent(new Event("change"));
  question.value = "Поправки к 590-П п. 3.21";
  submit();
  await setImmediate();
  const nodes=el("agent-search-results").children[0].children;
  assert.ok(nodes.some(n=>n.textContent===reading.change));
  assert.ok(nodes.some(n=>n.textContent===reading.timing));
  const links=nodes.filter(n=>n.href).map(n=>n.href);
  assert.deepEqual(links,[2,5].map(p=>"/api/agent/cbr/42/"+sha256+".pdf#page="+p).concat(fact.url));
});

test("broad public review is distinct from an answer, paged, and drops late results after logout",async()=>{
  const {view,el,question,submit}=workspace();
  let resolvePage,requested;
  const entry={authority:"cbr",match:"mention",document:"7334-У",page:1,text:"<img> см. 596-П",url:"javascript:noop"};
  const discovery={total:6,offset:0,counts:{mention:6},items:[entry]};
  const panel=setupAgentPanel({view,openSource(){},
    search:async()=>({evidence:[],decision:"unknown",hint:"Нужна сверка.",discovery}),
    discover:data=>new Promise(resolve=>{requested=data;resolvePage=resolve;})
  });
  const all=element=>[element,...(element.children||[]).flatMap(all)];
  panel.setAccount("owner");
  question.value="5 96-П";
  submit();
  await setImmediate();
  const results=el("agent-search-results");
  assert.equal(results.hidden,false);
  assert.match(el("agent-search-status").textContent,/Не знаю/);
  const elements=all(results);
  assert.ok(elements.some(el=>el.textContent.includes("Упоминание")));
  assert.ok(elements.some(el=>el.textContent.includes("<img> см.")));
  assert.equal(elements.some(el=>el.href||el.textContent.includes("Связать")),false);
  elements.find(el=>el.textContent==="Дальше").click();
  assert.equal(requested.query,"5 96-П");
  assert.equal(requested.offset,1);
  panel.setAccount(null);
  resolvePage({...discovery,items:[{...entry,text:"late"}]});
  await setImmediate();
  assert.equal(results.children.length,0);
  assert.equal(all(results).some(el=>el.textContent==="late"),false);
});

test("the archive opens the public pair on demand, ignores late translations and never renders source markup",async()=>{
  const {view,el,question,submit}=workspace();
  const entry={authority:"cbr",match:"text",document:"100-П",digest:"a".repeat(64),page:1,text:"Фонд",
    via_translation:true,parallel_key:"core.1."+"b".repeat(64)};
  const discovery={total:1,offset:0,counts:{text:1},items:[entry]};
  let resolveCopy;
  const sent=[];
  const panel=setupAgentPanel({view,openSource(){},
    search:async()=>({evidence:[],decision:"unknown",discovery}),
    parallel:data=>new Promise(resolve=>{sent.push(data);resolveCopy=resolve;})
  });
  const all=element=>[element,...(element.children||[]).flatMap(all)];
  const nodes=()=>all(el("agent-search-results"));
  const pair={page:1,digest:entry.digest,status:"translated",review_only:true,source:"ru",target:"en",
    segments:[{original:"Фонд",translation:"<script>Fund</script>"}]};
  for (const step of ["complete","wrong-version","logout"]) {
    panel.setAccount("owner");
    question.value="fund";
    submit();
    await setImmediate();
    assert.ok(nodes().some(node=>node.textContent.includes("переводе")));
    const handle=nodes().find(node=>node.className==="parallel-source");
    assert.ok(handle);
    const before=sent.length;
    handle.open=true;
    handle.dispatchEvent(new Event("toggle"));
    handle.dispatchEvent(new Event("toggle"));
    assert.equal(sent.length,before+1);
    assert.deepEqual(sent.at(-1),{key:entry.parallel_key});
    if(step==="logout")panel.setAccount(null);
    resolveCopy(step==="wrong-version"?{...pair,digest:"c".repeat(64)}:pair);
    await setImmediate();
    assert.equal(nodes().some(node=>node.textContent==="<script>Fund</script>"),step==="complete");
    assert.ok(!nodes().some(node=>node.innerHTML||node.href));
    if(step!=="logout")assert.ok(nodes().some(node=>node.textContent==="Фонд"));
  }
});

test("model abstention distinguishes no suitable option from ambiguity and unavailable verifier",async()=>{
  const {searchVerdict}=await import("../dataguard/workspace_assets/discovery.mjs");
  const items=[{id:"A",title:"Состав показателя"}];
  assert.match(searchVerdict({decision:"none",items}),/нет подходящего/i);
  assert.match(searchVerdict({decision:"unknown",items}),/не знаю/i);
  assert.match(searchVerdict({agent:"unavailable",decision:"unknown",items}),/недоступ/i);
  assert.match(searchVerdict({decision:"suggested",suggestion:"A",items}),/Состав показателя/);
});
