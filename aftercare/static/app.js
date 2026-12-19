"use strict";

const $ = id => document.getElementById(id);
const operations = {exchange: "换货", return: "退货", modify: "改单"};
const statuses = {pending: "待发货", delivered: "已送达", requested: "已受理"};
const preferences = {keyboard_sound: "键盘声音", budget: "预算", color: "颜色"};
const icons = {K1: "keyboard", T1: "temp", H1: "headset", M1: "mouse"};
const prompts = [
  ["查订单", "帮我看看最近有哪些订单。"],
  ["两件换货", "我想把机械键盘换成青轴，温控器换成支持 Google Home 的。"],
  ["修改需求", "等一下，温控器不换了，键盘还是换成茶轴吧。"],
  ["追加商品", "另外帮我把耳机退了，鼠标改成白色。"]
];

let token = localStorage.getItem("ac-session");
let current;
let busy = false;
let timer;
let selectedLine;

function add(parent, tag, text = "", cls = "") {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  parent.append(node);
  return node;
}

function icon(parent, name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#i-" + name);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  parent.append(svg);
}

function notify(message) {
  $("alert").hidden = false;
  $("alert").textContent = message;
  clearTimeout(timer);
  timer = setTimeout(() => $("alert").hidden = true, 4500);
}

async function api(path, body, session = token) {
  const headers = {"Content-Type": "application/json"};
  if (session) headers["X-Session"] = session;
  const response = await fetch("/api/" + path, {
    method: body ? "POST" : "GET", headers,
    body: body ? JSON.stringify(body) : undefined, cache: "no-store"
  });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(typeof data.detail === "string" ? data.detail : "请求参数有误");
    error.status = response.status;
    throw error;
  }
  return data;
}

const money = cents => "¥" + (Math.abs(cents) / 100).toFixed(2);
const delta = cents => cents ? (cents > 0 ? "补 " : "退 ") + money(cents) : "无差价";
const clock = seconds => seconds ? new Date(seconds * 1000)
  .toLocaleTimeString("zh-CN", {hour12: false, hour: "2-digit", minute: "2-digit"}) : "";

function showView(developer) {
  $("user-view").setAttribute("aria-pressed", String(!developer));
  $("dev-view").setAttribute("aria-pressed", String(developer));
  $("developer").hidden = !developer;
  $("assistant").hidden = developer;
  if (developer && current) renderTrace(current);
  if (!developer) scrollToLatest();
}

function closeDrawer() {
  if ($("drawer").open) $("drawer").close();
}

function orderOptions(node, order, item) {
  const options = add(node, "div", "", "options");
  add(options, "small", order.status === "pending" ? "修改规格" : "选择换货规格或退货");
  for (const [name, price] of Object.entries(item.options)) {
    const opt = add(options, "button", name);
    add(opt, "span", price === null ? "缺货" : delta(price - item.price));
    opt.disabled = price === null;
    opt.onclick = () => turn(item.name + (order.status === "pending" ? "改成" : "换成") + name);
  }
  if (order.status === "delivered") {
    add(options, "button", "申请退货").onclick = () => turn(item.name + "退货");
  }
}

function renderCatalog(state) {
  $("orders").replaceChildren();
  for (const [id, order] of Object.entries(state.orders)) {
    const group = add($("orders"), "div", "", "order");
    const label = add(group, "div", id, "order-label");
    add(label, "span", statuses[order.status] || order.status, "status " + order.status);
    for (const [line, item] of Object.entries(order.items)) {
      const open = selectedLine === line;
      const button = add(group, "button", "", "product");
      icon(add(button, "span", "", "thumb " + line), icons[line] || "box");
      const info = add(button, "span");
      add(info, "strong", item.name);
      add(info, "small", item.current + " · " + money(item.price));
      button.disabled = order.status === "requested";
      if (button.disabled) continue;
      icon(button, "chevron");
      button.setAttribute("aria-expanded", String(open));
      button.onclick = () => {
        selectedLine = open ? null : line;
        const index = [...$("orders").querySelectorAll(".product")].indexOf(button);
        renderCatalog(state);
        $("orders").querySelectorAll(".product")[index].focus({preventScroll: true});
      };
      if (open) orderOptions(group, order, item);
    }
  }

  const prefs = $("memories");
  prefs.replaceChildren();
  if (state.memories?.length) {
    for (const entry of state.memories) {
      const row = add(prefs, "p", "", "preference");
      add(row, "small", preferences[entry.key] || entry.key);
      add(row, "strong", entry.value);
    }
    add(prefs, "small", "新会话会沿用已保存的偏好。");
    add(prefs, "button", "清除全部偏好", "link").onclick = () => turn("忘记我的偏好");
  } else {
    add(prefs, "p", "你可以主动保存偏好，在新会话中继续使用。", "muted");
    const sample = "记住我喜欢安静的键盘";
    const button = add(prefs, "button", "试填偏好示例 ↗", "link");
    button.title = sample;
    button.onclick = () => {
      closeDrawer();
      $("message").value = sample;
      $("message").focus();
    };
  }
}

function bubble(role, text, time) {
  const row = add($("thread"), "div", "", "entry " + role);
  add(row, "div", text, "bubble");
  if (time) add(row, "small", clock(time));
}

function scrollToLatest() {
  $("thread").scrollTop = $("thread").scrollHeight;
}

function renderConversation(state) {
  $("thread").replaceChildren();
  for (const event of state.events) {
    bubble(event.role, event.text, event.time);
  }
  if (state.phase === "thinking") {
    bubble("assistant", "上一轮尚未完成。若已中断，请重新发送完整需求。");
  }
  if (state.events.length === 1 || state.memories?.length && state.revision === 1 && state.events.at(-1).private && state.events.at(-1).trace.includes("memory")) {
    const examples = add($("thread"), "div", "", "suggestions");
    add(examples, "small", "也可以这样问");
    const text = state.memories?.length
      ? "键盘有什么推荐？" : "我在办公室，键盘能安静一点吗？最多补50元";
    const example = add(examples, "button", text);
    icon(example, "chevron");
    example.onclick = () => turn(text);
  }
  scrollToLatest();

  $("quick").replaceChildren();
  for (const [index, [label, text]] of prompts.entries()) {
    const btn = add($("quick"), "button");
    const sent = state.events.some(e => e.role === "user" && e.text === text);
    add(btn, "span", sent ? "✓" : index + 1);
    add(btn, "strong", label);
    btn.title = text;
    btn.dataset.case = index + 1;
    btn.setAttribute("aria-label", text);
    btn.onclick = () => turn(text);
  }
}

function renderPlan(state) {
  const plan = $("plan");
  plan.replaceChildren();
  const ready = state.phase === "ready";
  $("draft-title").textContent = state.phase === "paused" ? "已暂停的方案" : "待确认方案";
  $("version").textContent = "v" + state.revision;
  if (state.phase === "paused") add(plan, "p", "上次的方案已暂停。请重新核对后再提交。", "warning");
  if (state.phase === "thinking") add(plan, "p", "正在核对需求，暂不能提交。", "warning");
  if (!state.plan.length) {
    add(plan, "p", "在对话中说出需求，或点选商品。提交前可在这里核对规格和差价。", "muted");
  }
  for (const row of state.plan) {
    const box = add(plan, "div", "", "plan-row");
    const head = add(box, "div", "", "row");
    add(head, "strong", row.name);
    add(head, "span", operations[row.action], "badge");
    add(box, "p", row.current + (row.target ? " → " + row.target : " · 预计退款"));
    const foot = add(box, "div", "", "row");
    add(foot, "small", row.order);
    add(foot, "span", delta(row.delta));
  }
  if (ready && state.plan.length) {
    add(plan, "small", "每单只能申请一次，请确认商品已选齐。", "disclaimer");
  }
  $("actions").hidden = !state.plan.length || state.phase === "thinking";
  $("submit").textContent = ready ? "确认提交 v" + state.revision : "重新核对";
  $("submit").onclick = ready ? () => submit(state.revision) : () => turn("重新核对");
  $("show-plan").hidden = !state.plan.length;
  $("history").replaceChildren();
  $("count").textContent = state.receipts.length + " 份回执";
  if (!state.receipts.length) add($("history"), "p", "受理后，回执会显示在这里。", "muted");
  for (const receipt of state.receipts) {
    const box = add($("history"), "div", "", "receipt");
    add(box, "strong", "已受理 · v" + receipt.revision);
    for (const item of receipt.items) {
      add(box, "p", item.name + operations[item.action] + (item.target ? " → " + item.target : ""));
    }
    add(box, "small", receipt.id);
  }
}

function render(state) {
  current = state;
  selectedLine = null;
  $("mode").textContent = state.mode === "模型" ? "模型 · 按调用计费" : state.mode;
  renderCatalog(state);
  renderConversation(state);
  renderPlan(state);
  if (!$("developer").hidden) renderTrace(state);
}

async function run(fn) {
  if (busy) return;
  busy = true;
  $("assistant").setAttribute("aria-busy", "true");
  $("composer").querySelector("button").disabled = $("submit").disabled = $("fresh").disabled = true;
  try {
    await fn();
  } catch (error) {
    notify(error.message);
    if (token) {
      try {
        render(await api("session"));
      } catch {
        notify("无法同步会话，请刷新后重试。");
      }
    }
  } finally {
    busy = false;
    $("assistant").setAttribute("aria-busy", "false");
    $("composer").querySelector("button").disabled = $("submit").disabled = $("fresh").disabled = false;
  }
}

async function create(previous = token) {
  const result = await api("sessions", {}, previous);
  token = result.token;
  localStorage.setItem("ac-session", token);
  $("message").value = "";
  showView(false);
  render(await api("session"));
}

function turn(text, manual = false) {
  if (!text.trim() || !current || busy) return;
  closeDrawer();
  run(async () => {
    if (manual) $("message").value = "";
    $("thread").querySelector(".suggestions")?.remove();
    bubble("user", text);
    bubble("assistant", "正在核对需求…");
    scrollToLatest();
    try {
      render(await api("turn", {revision: current.revision, text}));
    } catch (error) {
      if (manual && !$("message").value) $("message").value = text;
      throw error;
    }
  });
}

function submit(revision) {
  run(async () => {
    const receipt = await api("confirm", {revision});
    render(await api("session"));
    notify("已受理 · " + receipt.id);
  });
}

$("user-view").onclick = () => showView(false);
$("dev-view").onclick = () => showView(true);
$("fresh").onclick = () => run(() => create());
$("clear").onclick = () => turn("清空方案");
$("policy").onclick = () => turn("售后政策");
$("show-plan").onclick = () => $("draft").focus();
$("show-orders").onclick = () => {
  $("drawer").append($("catalog"));
  $("drawer").showModal();
};
$("drawer").onclose = () => $("catalog-slot").append($("catalog"));
document.querySelector(".dismiss").onclick = closeDrawer;
$("composer").onsubmit = e => {
  e.preventDefault();
  turn($("message").value, true);
};
$("message").onkeydown = e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $("composer").requestSubmit();
  }
};
window.addEventListener("DOMContentLoaded", () => run(async () => {
  if (token) {
    try {
      render(await api("session"));
      return;
    } catch (e) {
      if (e.status !== 404) throw e;
    }
  }
  await create(null);
}));
