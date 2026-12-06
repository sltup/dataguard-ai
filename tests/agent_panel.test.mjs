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
  form.elements = { question, project, use_model: model };
  form.reset = () => {
    question.value = project.value = "";
    model.checked = false;
  };
  const submit = () => form.dispatchEvent(new Event("submit", { cancelable: true }));
  return { view, el, panel, question, project, submit };
}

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
