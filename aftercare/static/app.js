const $ = id => document.getElementById(id);
const ops = {exchange:"换货",return:"退货",modify:"改单"};
const stateNames = {pending:"待发货",delivered:"已送达",requested:"已受理"};
let token = localStorage.getItem("ac-session"), current, busy=false, timer;
function add(parent, tag, text, cls="") {
  const el = document.createElement(tag);
  el.className = cls;
  el.textContent = text;
  parent.append(el);
  return el;
}
function notify(message) {
  $("alert").hidden = false;
  $("alert").textContent = message;
  clearTimeout(timer);
  timer=setTimeout(()=>$("alert").hidden=true,4500);
}
async function api(path, body) {
  const response = await fetch("/api/"+path, {
    method:body?"POST":"GET", headers:{"Content-Type":"application/json","X-Session":token||""},
    body:body?JSON.stringify(body):undefined, cache:"no-store"
  });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(typeof data.detail==="string"?data.detail:"请求参数有误");
    error.status=response.status;
    throw error;
  }
  return data;
}
function options(order,item) {
  const el=$("options");
  el.replaceChildren();
  for (const [name,price] of Object.entries(item.options)){
    const opt=add(el,"button",name+(price===null?" · 缺货":""));
    opt.disabled=price===null;
    opt.onclick=()=>turn(item.name+(order.status==="pending"?"改成":"换成")+name);
  }
  if(order.status==="delivered")add(el,"button","退货").onclick=()=>turn(item.name+"退货");
  add(el,"button","收起").onclick=()=>el.replaceChildren();
}
function render(state) {
  current=state;
  for(const key of ["orders","options","thread","plan","history","trace"])$(key).replaceChildren();
  $("mode").textContent=state.mode==="模型" ? "模型 · 按调用计费" : state.mode;
  for (const [id,order] of Object.entries(state.orders)){
    for(const item of Object.values(order.items)){
      const btn=add($("orders"),"button","");
      const row=add(btn,"div","","row");
      add(row,"strong",item.name);
      add(row,"small",item.current);
      add(btn,"span",id+" · "+stateNames[order.status]);
      btn.disabled=order.status==="requested";
      btn.onclick=()=>options(order,item);
    }
  }
  for (const e of state.events){
    add($("thread"),"div",e.text,"bubble "+e.role);
    if(e.trace.length)add($("trace"),"p","v"+e.revision+"  "+e.trace.join(" → ").replace(/(\d+) ms/g,"$1ms"));
  }
  if(!$("trace").childElementCount)add($("trace"),"small","发送需求后，在这里查看工具调用顺序。");
  $("thread").scrollTop=$("thread").scrollHeight;
  $("trace").scrollTop=$("trace").scrollHeight;
  $("version").textContent="v"+state.revision;
  if(state.phase==="thinking")add($("plan"),"p","处理中。若中断，请重新发送需求。","warn");
  if(state.phase==="paused")add($("plan"),"p","已暂停 · 以下为上一次有效草案","warn");
  if(!state.plan.length)add($("plan"),"p","选择商品或输入需求。提交前，请逐项核对商品、规格和差价。","note");
  for(const r of state.plan){
    const box=add($("plan"),"div","","item");
    const row=add(box,"div","","row");
    add(row,"strong",r.name+" · "+ops[r.action]);
    add(row,"span",r.delta?(r.delta>0?"补":"退")+" ¥"+(Math.abs(r.delta)/100).toFixed(2):"无差价");
    add(box,"small",r.order+"　"+r.current+(r.target?" → "+r.target:""));
  }
  $("actions").hidden=!state.plan.length;
  $("submit").textContent=state.phase==="ready"?"确认提交 v"+state.revision:"重新核对";
  $("submit").onclick=state.phase==="ready"?()=>submit(state.revision):()=>turn("重新核对");
  $("count").textContent=state.receipts.length+" 份回执";
  if(!state.receipts.length)add($("history"),"small","还没有提交过申请");
  for(const r of state.receipts){
    const box=add($("history"),"div","v"+r.revision+" · "+r.id,"item");
    for (const item of r.items)add(box,"small",item.name+ops[item.action]+" "+item.target);
  }
}
async function run(fn){
  if(busy)return;
  busy=true;
  $("composer").querySelector("button").disabled=true;
  $("submit").disabled=true;
  try {await fn();}
  catch (error){
    notify(error.message);
    if(token)try {render(await api("session"));}catch{}
  }finally{
    busy=false;
    $("composer").querySelector("button").disabled=false;
    $("submit").disabled=false;
  }
}
async function create(){
  token=(await api("sessions",{})).token;
  localStorage.setItem("ac-session",token);
  render(await api("session"));
}
function turn(text){
  if(!text.trim()||!current)return;
  run(async()=>{
    $("message").value="";
    const el=add($("thread"),"div","正在核对…","bubble");
    el.scrollIntoView({block:"nearest"});
    render(await api("turn",{revision:current.revision,text}));
  });
}
function submit(revision){
  run(async()=>{
    const receipt=await api("confirm",{revision});
    render(await api("session"));
    notify("已受理 · "+receipt.id);
  });
}
$("fresh").onclick=()=>run(create);
$("clear").onclick=()=>turn("清空方案");
$("composer").onsubmit=e=>{e.preventDefault();turn($("message").value);};
$("message").onkeydown=e=>{
  if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();$("composer").requestSubmit();}
};
for (const btn of $("quick").children) btn.onclick=()=>turn(btn.textContent);
run(async()=>{
  if(token)try {render(await api("session"));return;}catch(e){if(e.status!==404)throw e;}
  await create();
});
