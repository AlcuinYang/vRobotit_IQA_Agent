// Run with Node 22.15+ from the repo: node tests/scenarios_ui.mjs
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { execFileSync } from "node:child_process";
const base = new URL("../iqagent/web/static/", import.meta.url);
const vue = new URL("vendor/vue.esm-browser.prod.js", base).href;
registerHooks({ resolve(name, ctx, next) {
  return name === "vue" ? { url: vue, shortCircuit: true } : next(name, ctx);
}});
const { compile, proxyRefs } = await import(vue);
globalThis.document = { documentElement: { dataset: {} }, createElement: () => ({
  // Vue uses a temporary element to decode attribute entities such as &&.
  set innerHTML(html) {
    this.children = [{ getAttribute: () => html.match(/foo="(.*)"/)?.[1] }];
    this.textContent = html;
  }
}) };
globalThis.window = { innerWidth: 1200 };
const storage = new Map();
globalThis.localStorage = { getItem: k => storage.get(k), setItem: (k,v) => storage.set(k,v) };
const load = path => import(new URL("js/" + path + ".js", base));
const store = await load("store");
const { state, currentSession, currentScenario, sendMessage, createNewSession } = store;
const {default: Sidebar} = await load("components/SidebarNav");
const {default: Chat} = await load("components/ChatView");
const scenarios = JSON.parse(execFileSync(process.env.PYTHON || "python3",
  ["-c", "import json; from iqagent.scenarios import SCENARIOS; print(json.dumps(SCENARIOS))"]));
const sent = [];
globalThis.fetch = async (url, options) => {
  if (url === "/api/chat/stream") {
    sent.push(JSON.parse(options.body));
    return new Response('event: done\ndata: {"reply":"ok"}\n\n');
  }
  return Response.json({runs: []});
};
state.info.scenarios = scenarios;
store.initSessionIfNeeded();
const side = proxyRefs(Sidebar.setup());
const chat = proxyRefs(Chat.setup());
const renderSide = compile(Sidebar.template);
const renderChat = compile(Chat.template);
function find(node, test) {
  if (!node || typeof node !== "object") return;
  if (test(node)) return node;
  if (Array.isArray(node.children)) for (const child of node.children) {
    const match = find(child, test);
    if (match) return match;
  }
}
const button = (render, ctx, test) => find(render(ctx, []), n => n.type === "button" && test(n.props));
button(renderSide, side, p => p["aria-expanded"] !== undefined).props.onClick();
const choices = () => {
  const list = [];
  find(renderSide(side, []), n => {if(n.props?.class?.includes("scenario-choice")) list.push(n);});
  return list;
};
assert.equal(choices().length, 4);
const cancel = () => button(renderChat, chat, p => p.title === "取消评测场景").props.onClick();
state.inputText = "只看曝光";
state.pendingFiles = [{name:"a",path:"a.jpg"},{name:"b",path:"b.jpg"}];
for (const idx of [0,1,2,3]) {
  choices()[idx].props.onClick();
  assert.equal(currentScenario.value.id, scenarios[idx].id);
  assert.equal(chat.canSend, idx < 2);
  cancel();
  assert.equal(currentScenario.value, undefined);
  assert.equal(state.pendingFiles.length, 2);
  assert.equal(state.inputText, "只看曝光");
}
state.inputText = "";
choices()[1].props.onClick();
await sendMessage();
assert.equal(sent[0].scenario_id, "screening");
assert.match(sent[0].message, /^逐张筛查/);
const old = currentSession.value.id;
const originalItems = currentSession.value.items.length;
choices()[1].props.onClick();
assert.equal(currentSession.value.id, old);
createNewSession();
const fresh = currentSession.value.id;
assert.notEqual(fresh, old);
assert.equal(currentScenario.value.id, "screening");
assert.equal(currentSession.value.items.length, 0);
createNewSession();
assert.equal(currentSession.value.id, fresh);
assert.equal(currentScenario.value.id, "screening");
store.selectSession(old);
state.inputText = "只比较曝光";
state.pendingFiles = [{name:"a",path:"a.jpg"}];
choices()[0].props.onClick();
assert.notEqual(currentSession.value.id, old);
assert.equal(currentSession.value.items.length, 0);
assert.equal(currentScenario.value.id, "competitive");
assert.equal(state.inputText, "只比较曝光");
assert.equal(state.pendingFiles.length, 1);
await sendMessage();
assert.equal(sent[1].scenario_id, "competitive");
assert.notEqual(sent[0].session_id, sent[1].session_id);
store.selectSession(old);
assert.equal(currentSession.value.items.length, originalItems);
assert.equal(currentScenario.value.id, "screening");
store.selectScenario(null);
assert.equal(currentSession.value.id, old);
await sendMessage("再看一次");
assert.ok(!("scenario_id" in sent[2]));
console.log("PASS: Vue templates, scenario choices, cancellation, attachments, session isolation and SSE payloads");

const {prepareReview, rankedGroups, rerank, screening} = await load("review");
const {default: Review} = await load("components/ScenarioReview");
const row = (path, a, b) => ({path, scores:[
  {key:"exposure", name:"曝光", score:a, source:["m1","1"]},
  {key:"clarity", name:"清晰度", score:b, source:["m2","1"]}
]});
const review = prepareReview({kind:"competitive", rows:[
  row("1234abcd-夜景__A.jpg",95,70),row("夜景__B.jpg",65,90),row("夜景__C.jpg",70,80),
  row("人像__A.jpg",80,83),row("人像__B.jpg",75,79),row("c.jpg",75,79)
]});
assert.equal(rankedGroups(review)[0].entries[0].row.device,"A");
assert.match(rankedGroups(review)[1].reason,/缺少对应样张/);
assert.match(rankedGroups(review)[2].reason,/核对/);
review.rows.pop();
assert.match(rerank(review,"去掉曝光重新排名"),/B 2→1/);
assert.equal(rankedGroups(review)[0].entries[0].row.device,"B");
assert.match(rerank(review,"只看暗部噪声和细节保留，哪款手机表现最好？"),/无法/);
assert.deepEqual([screening(row("a",85,90)),screening(row("b",22,null)),screening(row("c",22,70))].map(x=>x.grade),["未见明显异常","证据不足","高风险"]);
assert.equal(scenarios[1].label, "批量画质质检");
assert.equal(screening(row("threshold",40,80)).grade,"需复核");
assert.equal(screening(row("threshold",80,80)).grade,"未见明显异常");
const mock = row("demo",20,99);
mock.scores[0].mock = true;
assert.equal(screening(mock).grade,"证据不足");
const oldRow = {...row("test",95,95),manual:"建议保留"};
prepareReview({kind:"screening",rows:[oldRow]});
assert.equal(oldRow.manual,undefined);
assert.equal(oldRow.legacyManual,"建议保留");
assert.equal(oldRow.grade,"未见明显异常");
const dark = row("dark",95,99);
dark.scores[0].direction = "偏暗";
assert.equal(screening(dark).grade,"需复核");
const renderReview = compile(Review.template);
for (const model of [review,prepareReview({kind:"screening",rows:[row("a",80,75)]})]) {
  const ctx = proxyRefs({...Review.setup({review:model}),review:model});
  assert.equal(renderReview(ctx,[]).type,"section");
}
console.log("PASS: group matching, incomplete coverage, reranking, missing scores, triage and result templates");
