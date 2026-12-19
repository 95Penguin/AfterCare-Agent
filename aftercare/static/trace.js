"use strict";

// Read-only: replay recorded observations; never reissue requests to the model or order API.
const statusLabels = {ok: "完成", error: "异常", retry: "修正", blocked: "已拦截"};
const phaseLabels = {idle: "无待办", paused: "已暂停", ready: "待确认", thinking: "处理中"};
const toolLabels = {
  replan: "备选方案核验", budget: "补差上限", orders: "订单摘要",
  list_orders: "查询订单", read_plan: "读取草案", policy: "核对规则", decide: "生成决策",
  normalize: "规范化参数", repair: "修正参数", model: "模型请求", validate_plan: "校验草案",
  memory: "偏好记忆", recommend: "筛选推荐", commit: "提交申请", check_quote: "核对差价"
};

function safeText(text) {
  return String(text)
    .replace(/(?:bearer\s+|sk-)[\w.-]{8,}/gi, "[已隐藏]")
    .replace(/((?:api[_-]?key|authorization|x-session|password|session_id)\s*[=:]\s*)[^\s,;]+/gi, "$1[已隐藏]")
    .replace(/1[3-9]\d{9}/g, "[号码已隐藏]")
    .replace(/[\w.+-]+@[\w.-]+\.[a-z]+/gi, "[邮箱已隐藏]");
}

function pretty(data) {
  return JSON.stringify(data, (key, value) => {
    if (/^(?:token|secret|authorization|password|x-session|session_id|reasoning_content|.*api[_-]?key)$/i.test(key)) {
      return "[已隐藏]";
    }
    return typeof value === "string" ? safeText(value) : value;
  }, 2);
}

function metrics(e) {
  const trace = e.trace || [];
  const requests = trace.filter(s => /^LLM /.test(s));
  const times = trace.find(s => /^\d+ ms$/.test(s));
  const usage = requests.map(s => s.match(/(\d+) tokens/)?.[1]);
  const tokens = requests.length && !usage.includes(undefined)
    ? usage.reduce((sum, n) => sum + Number(n), 0) : null;
  return {
    calls: requests.length || null, tokens, ms: times ? parseInt(times, 10) : null,
    ...e.metrics
  };
}

function outcome(e) {
  const trace = e.trace || [];
  const steps = e.steps || [];
  if (trace.includes("commit") || steps.some(s => s.tool === "commit" && s.status === "ok")) {
    return ["ok", "已受理"];
  }
  if (trace.includes("invalid_selection")) return ["blocked", "校验未过"];
  if (trace.some(s => /Error|Timeout/.test(s))) return ["error", "调用异常"];
  if (e.phase === "paused") return ["blocked", "已暂停"];
  if (steps.at(-1)?.status === "blocked" || steps.at(-1)?.status === "error") {
    const status = steps.at(-1).status;
    return [status, statusLabels[status]];
  }
  return ["ok", phaseLabels[e.phase] || "已记录"];
}

function showDiff(container, before, after) {
  add(container, "h3", "方案变化");
  if (!Array.isArray(after) || !Array.isArray(before)) {
    add(container, "p", "本轮或上一轮未记录方案快照，无法比较。", "muted");
    return;
  }
  const prior = new Map(before.map(r => [r.line, r]));
  const next = new Map(after.map(r => [r.line, r]));
  const describe = r => operations[r.action] + (r.target ? " · " + r.target : "") + "（" + delta(r.delta) + "）";
  const ids = new Set([...prior.keys(), ...next.keys()]);
  if (!ids.size) add(container, "p", "本轮无待提交项目。", "muted");
  for (const id of ids) {
    const old = prior.get(id);
    const item = next.get(id);
    const same = old && item && describe(old) === describe(item);
    const row = add(container, "div", "", "diff");
    add(row, "span", !old ? "新增" : !item ? "移除" : same ? "保留" : "修改", "badge");
    const label = add(row, "div");
    add(label, "strong", (item || old).name + " · " + id);
    const values = same ? [item] : [old, item].filter(Boolean);
    add(label, "small", values.map(describe).join(" → "));
  }
}

function renderSteps(container, e) {
  add(container, "h3", "执行步骤");
  if (!e.steps?.length) {
    add(container, "p", "旧记录仅含步骤名，未保存工具参数和观察结果。", "muted");
    add(container, "pre", safeText((e.trace || []).join(" → ")));
    return;
  }
  for (const [i, step] of e.steps.entries()) {
    const details = add(container, "details", "", "step");
    const summary = add(details, "summary");
    add(summary, "span", String(i + 1).padStart(2, "0"), "index");
    const label = add(summary, "strong", toolLabels[step.tool] || "工具");
    add(label, "code", safeText(step.tool));
    if (Number.isFinite(step.ms)) add(summary, "small", step.ms + " ms");
    add(summary, "span", statusLabels[step.status] || "已记录", "badge " + step.status);
    icon(summary, "chevron");
    details.open = ["error", "retry", "blocked"].includes(step.status);
    for (const [name, value] of [["输入参数", step.input], ["观察结果", step.output]]) {
      add(details, "small", name);
      add(details, "pre", value == null ? "未记录" : pretty(value));
    }
  }
}

function showTurn(entries, index) {
  const {e, input} = entries[index];
  const container = $("trace");
  container.replaceChildren();
  for (const [i, btn] of [...$("turns").children].entries()) {
    btn.setAttribute("aria-pressed", String(i === index));
    if (i === index) {
      const list = $("turns");
      if (btn.offsetLeft + btn.offsetWidth > list.scrollLeft + list.clientWidth) {
        list.scrollLeft = btn.offsetLeft + btn.offsetWidth - list.clientWidth;
      } else if (btn.offsetLeft < list.scrollLeft) list.scrollLeft = btn.offsetLeft;
      if (btn.offsetTop + btn.offsetHeight > list.scrollTop + list.clientHeight) {
        list.scrollTop = btn.offsetTop + btn.offsetHeight - list.clientHeight;
      } else if (btn.offsetTop < list.scrollTop) list.scrollTop = btn.offsetTop;
    }
  }
  const line = add(container, "div", "", "row");
  add(line, "strong", "v" + e.revision + " · " + clock(e.time));
  const pager = add(line, "div", "", "pager");
  for (const [offset, label] of [[-1, "上一条"], [1, "下一条"]]) {
    const btn = add(pager, "button", label);
    btn.disabled = !entries[index + offset];
    btn.onclick = () => showTurn(entries, index + offset);
  }

  const numbers = metrics(e);
  const strip = add(container, "div", "", "metrics");
  for (const [key, label] of [["calls", "模型请求"], ["tokens", "Tokens"], ["ms", "耗时 / ms"], ["repairs", "修正次数"]]) {
    const box = add(strip, "div");
    add(box, "small", label);
    add(box, "strong", Number.isFinite(numbers[key]) ? numbers[key].toLocaleString() : "—");
  }
  for (const [role, text] of [["用户", input], ["助手", e.text]]) {
    const message = add(container, "div", "", "transcript");
    add(message, "small", role);
    add(message, "span", safeText(text));
  }

  if (e.trace?.includes("invalid_selection")) {
    add(container, "p", "业务校验拦截了提交草案。请比对订单行、操作类型与目标规格。", "warning");
  } else if (e.trace?.includes("ModelError")) {
    add(container, "p", "模型调用未完成有效决策，请检查本轮最后一次返回。", "warning");
  }
  if (outcome(e)[1] !== "已受理") {
    showDiff(container, index ? entries[index - 1].e.plan : [], e.plan);
  }
  renderSteps(container, e);
  container.scrollTop = 0;
}

function renderTrace(state) {
  const turns = $("turns");
  turns.replaceChildren();
  $("trace").replaceChildren();
  const entries = [];
  const pending = new Map();
  for (const e of state.events) {
    if (e.role === "user") {
      pending.set(e.revision, e.text);
      continue;
    }
    if (e.role !== "assistant" || !e.revision) continue;
    const input = pending.get(e.revision);
    pending.delete(e.revision);
    entries.push({e, input: input || (outcome(e)[1] === "已受理" ? "确认提交" : "核对申请")});
  }
  if (!entries.length) {
    add($("trace"), "p", "暂无回放。请先在售后助手里发送一条需求。", "muted");
    return;
  }
  for (const [index, {e, input}] of entries.entries()) {
    const [status, label] = outcome(e);
    const btn = add(turns, "button");
    const row = add(btn, "div", "", "row");
    add(row, "small", "v" + e.revision + " · " + clock(e.time));
    add(row, "span", label, "badge " + status);
    add(btn, "p", safeText(input));
    btn.onclick = () => showTurn(entries, index);
  }
  showTurn(entries, entries.length - 1);
}

// Static, paired observations: opening this comparison does not invoke either planner.
function compareRuns(report) {
  const container = $("experiment");
  container.replaceChildren();
  const {before, after, model} = report;
  add(container, "h2", "四轮对话回归 · " + model);
  add(container, "p", "同一组模拟订单和用户消息，逐轮核对订单行、操作与差价。以下是第二次实测记录，不会再次请求模型。", "muted");
  const grid = add(container, "div", "", "compare-table");
  add(grid, "strong", "任务进度");
  const labels = ["v0.2", "v0.3"];
  [before, after].forEach((report, i) => {
    const info = add(grid, "div");
    add(info, "strong", labels[i] + " · " + report.turns_passed + "/" + report.turns_total + " 轮通过");
    add(info, "small", report.calls + " 次请求 · " + report.tokens.toLocaleString() + " tokens");
  });
  const failures = {planner_error:"工具协议异常",invalid_selection:"商品校验未过",incomplete_order_lookup:"查单不全",missing_draft:"没有草案",wrong_items_or_price:"商品或差价错误"};
  for (const [index, result] of after.cases[0].turns.entries()) {
    add(grid, "div", result.turn + ". " + result.text);
    for (const turn of [before.cases[0].turns[index],result]) {
      const cell = add(grid, "div");
      const error = turn.failures[0];
      add(cell, "span", error ? (failures[error] || error) : "通过", "badge " + (error ? "error" : "ok"));
      add(cell, "small", turn.calls + " 次 · " + turn.tokens.toLocaleString() + " tokens");
      for (const item of turn.draft) {
        const [line, action, target, cents] = item.split(":");
        add(cell, "p", [line, operations[action], target, delta(Number(cents))].filter(Boolean).join(" · "));
      }
    }
  }
  add(container, "p", "新版在临时库中模拟确认并重试，核对只有一份回执。该脚本用于复现特定故障，不能推断总体成功率。", "muted");
}
$("comparison").onclick = async () => {
  const on = $("experiment").hidden;
  $("experiment").hidden = !on;
  $("replay").hidden = on;
  $("comparison").setAttribute("aria-pressed",String(on));
  $("comparison").textContent = on ? "返回轨迹" : "版本对照";
  if (!on || $("experiment").childElementCount) return;
  try {
    const r = await fetch("/benchmark.json");
    if (!r.ok) throw new Error();
    compareRuns(await r.json());
  } catch {
    $("experiment").replaceChildren();
    notify("无法读取对照记录，请稍后再试。");
  }
};
