"use strict";
const $ = id => document.getElementById(id);
const escapeHTML = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const labels = {queued:"排队中",running:"执行中",cancelling:"取消中",cancelled:"已取消",verified:"验收通过",incomplete:"未完成",environment_error:"环境异常",error:"错误",rejected:"已拒绝",interrupted:"运行中断",passed:"通过",blocked:"阻止"};
const active = s => ["queued","running","cancelling"].includes(s);
const reasonText = value => ({
  public_and_acceptance_passed:"公开测试与独立验收均已通过。",
  step_budget_exhausted:"已用完步骤预算，任务尚未完成。请查看最后的工具结果。",
  token_budget_exhausted:"已达到 token 预算，后续操作已停止。",
  time_budget_exhausted:"已达到时间预算，任务尚未完成。",
  cancelled_by_user:"运行已取消。",
  expected_exactly_one_tool_call:"模型未返回可执行的单个工具调用，请查看轨迹。",
  baseline_environment_error:"原始代码测试环境异常，请检查 Docker 与测试日志。",
  verification_environment_error:"最终验收环境异常，不能确认修复成功。",
  tool_environment_error:"工具执行环境异常，已停止后续操作。",
  runtime_error:"运行异常，请查看报告中的错误类型与操作说明。",
  read_only_files_changed:"检测到受保护文件发生修改，结果已拒绝。",
  repeated_action_without_workspace_change:"连续重复相同操作且文件未变化，已停止循环。",
  model_response_incomplete:"模型响应未完整结束，请检查预算与服务状态。"
}[value] || value);
const badge = s => '<span class="badge '+(["passed","verified"].includes(s)?"good":active(s)?"busy":"bad")+'">'+escapeHTML(labels[s] || s)+'</span>';
const modeLabel = m => m.mode==="reference" ? "已知正确补丁对照 · 非模型成绩" : m.mode==="replay" ? "固定演示 · 非模型成绩" : escapeHTML(m.provider)+" / "+escapeHTML(m.model);
function assurancePanel(d) {
  if(!d.contract)return '<p class="reason">旧版记录没有增强验收契约，请重新运行后查看需求覆盖。</p>';
  const observation=d.recheck?.observation;
  const statuses=new Map((observation?.requirements||[]).map(r=>[r.id,r.passed]));
  return '<h3>需求与测试映射</h3><p class="muted">覆盖表示已声明的需求具有用例，不代表不存在遗漏需求。</p>'+
    d.contract.requirements.map(r=>'<div class="requirement-row"><strong>'+escapeHTML(r.id)+' · '+escapeHTML(r.text)+'</strong> '+
      (statuses.has(r.id)?badge(statuses.get(r.id)?"passed":"blocked"):"等待独立评分")+'<small>用例：'+escapeHTML(r.cases.join("、"))+'</small></div>').join("")+
    '<details data-key="recheck"><summary>干净环境复验与逐项评分</summary><pre>'+escapeHTML(JSON.stringify(d.recheck,null,2))+'</pre></details>'+
    '<details data-key="receipt"><summary>本机证据凭据（HMAC）</summary><p>凭据依赖本机私密密钥。导出文件不含密钥，其他机器不能仅凭 ZIP 验证其真实性。</p><pre>'+escapeHTML(JSON.stringify(d.receipt,null,2))+'</pre></details>';
}
let config, selected = null, runs = [], lastDetail = "", polling = false;
function notify(message) { $("notice").textContent=message; $("notice").hidden=!message; }
async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {method:"POST",headers:{"Content-Type":"application/json","X-AgentPact-Token":config.token},body:JSON.stringify(body)});
  const result = await response.json();
  if(!response.ok) throw new Error(result.error || "请求失败");
  return result;
}
function modeChanged() {
  const real=$("mode").value==="run";
  $("provider").disabled=!real; $("model").disabled=!real;
  $("mode-note").textContent=real ? "真实模型将读取任务代码并调用工具，会产生所选服务的 API 费用。" : "固定演示验证工具与容器流程，不代表模型能力；仍需 Docker。";
}
function renderRuns() {
  const query=$("filter").value.toLowerCase();
  const visible=runs.filter(r=>(r.id+r.task_name+(labels[r.status]||r.status)).toLowerCase().includes(query));
  $("runs").innerHTML=visible.length ? visible.map(r=>'<button type="button" class="run '+(selected===r.id?"selected":"")+'" data-id="'+escapeHTML(r.id)+'"><div class="run-title"><span>'+escapeHTML(r.task_name)+'</span>'+badge(r.status)+'</div><small>'+modeLabel(r)+'</small><small>'+escapeHTML(r.id)+'</small></button>').join("") : '<p class="empty">没有匹配的记录。可以先创建一次运行。</p>';
  document.querySelectorAll(".run").forEach(b=>b.onclick=()=>{selected=b.dataset.id;lastDetail="";history.replaceState(null,"","#"+selected);renderRuns();refreshDetail().catch(e=>notify(e.message));});
  for(const id of ["baseline","candidate"]) {
    const value=$(id).value;
    const options=runs.filter(r=>!active(r.status)).map(r=>'<option value="'+escapeHTML(r.id)+'">'+escapeHTML(r.task_name+" · "+r.id)+'</option>').join("");
    if($(id).innerHTML!==options) {$(id).innerHTML=options;if([...$(id).options].some(o=>o.value===value))$(id).value=value;}
  }
}
async function refreshDetail() {
  if(!selected)return;
  const id=selected, d=await api("/api/runs/"+encodeURIComponent(id));
  if(id!==selected)return;
  const serialized=JSON.stringify(d);if(serialized===lastDetail)return;lastDetail=serialized;
  const expanded=new Set([...$("detail").querySelectorAll("details[open]")].map(e=>e.dataset.key));
  const r=d.report||d.progress||{}, m=d.manifest, state=d.state.status;
  const checks=d.gate ? '<h3>AgentPact 门控 '+badge(d.gate.status)+'</h3>'+d.gate.checks.map(c=>'<div class="gate-row '+(c.status==="passed"?"":"fail")+'"><span class="icon">'+(c.status==="passed"?"✓":"×")+'</span><div>'+escapeHTML(c.label)+'<small>'+escapeHTML(reasonText(c.detail))+'</small></div></div>').join("") : '<p class="muted">门控等待完整运行证据；尚未作出通过判断。</p>';
  const eventNames={run_started:"运行开始",baseline:"原始代码测试",model_response:"模型工具请求",tool_result:"工具执行结果",run_finished:"运行结束",run_error:"运行错误"};
  const events=d.events.map((e,i)=>'<details class="event" data-key="event-'+i+'"><summary><time>'+escapeHTML((e.time||"").slice(11,19))+'</time>'+escapeHTML(eventNames[e.event]||e.event)+(e.name?" · "+escapeHTML(e.name):"")+'</summary><pre>'+escapeHTML(JSON.stringify(e,null,2))+'</pre></details>').join("");
  $("detail").innerHTML='<div class="detail-head"><div><h2>'+escapeHTML(m.task_name)+' '+badge(state)+'</h2><p class="run-id">'+escapeHTML(d.id)+'</p></div><div class="actions">'+(active(state)?'<button id="cancel">取消运行</button>':'<a href="/api/runs/'+encodeURIComponent(id)+'/download">导出证据 ZIP ↓</a>')+'</div></div>'+
    '<p class="muted">'+modeLabel(m)+'</p>'+
    '<div class="stats">'+[["步骤",r.steps],["Token",r.total_tokens],["耗时 / 秒",r.elapsed_seconds],["外部测试",r.verification?.acceptance?.tests_run]].map(([name,value])=>'<div class="stat"><strong>'+escapeHTML(value??"—")+'</strong><span>'+name+'</span></div>').join("")+'</div>'+
    '<p class="reason">'+escapeHTML(reasonText(d.state.reason))+'</p>'+checks+assurancePanel(d)+
    '<h3>执行时间线</h3><div class="timeline">'+(events||'<p class="muted">等待执行事件…</p>')+'</div>'+
    '<details data-key="patch" open><summary>代码补丁</summary><pre>'+ (d.patch?d.patch.split("\n").map(line=>'<span class="'+(line.startsWith("+")?"patch-add":line.startsWith("-")?"patch-remove":"")+'">'+escapeHTML(line)+'</span>').join("\n"):"尚无补丁。")+'</pre></details>'+
    '<details data-key="manifest"><summary>任务与配置</summary><pre>'+escapeHTML(JSON.stringify(m,null,2))+'</pre></details>'+
    '<details data-key="report"><summary>完整验收报告</summary><pre>'+escapeHTML(JSON.stringify(d.report,null,2))+'</pre></details>';
  for(const e of $("detail").querySelectorAll("details"))if(expanded.has(e.dataset.key))e.open=true;
  if($("cancel"))$("cancel").onclick=async()=>{try{await api("/api/runs/"+id+"/cancel",{});notify("已请求取消，将在当前操作结束后停止。");lastDetail="";await refreshDetail();}catch(e){notify(e.message);}};
}
async function refresh() {
  if(polling)return;polling=true;
  try{runs=await api("/api/runs");renderRuns();await refreshDetail();}
  catch(e){notify("连接或读取失败："+e.message+"。服务停止后，请重新启动并刷新。");}
  finally{polling=false;}
}
$("launch-form").onsubmit=async event=>{
  event.preventDefault();$("launch").disabled=true;notify("");
  try {
    const result=await api("/api/runs",{task_id:$("task").value,mode:$("mode").value,provider:$("provider").value,model:$("model").value,
      limits:{max_steps:Number($("steps").value),max_seconds:Number($("seconds").value),max_total_tokens:Number($("tokens").value)}});
    selected=result.id;lastDetail="";history.replaceState(null,"","#"+selected);await refresh();
  }catch(e){notify(e.message);}finally{$("launch").disabled=false;}
};
$("mode").onchange=modeChanged;
$("task").onchange=()=>{if($("task").value!=="slugify")$("mode").value="run";modeChanged();};
$("provider").onchange=()=>{$("model").value=$("provider").value==="deepseek"?config.environment.deepseek_model:config.environment.model;};
$("filter").oninput=renderRuns;$("refresh").onclick=refresh;
$("compare").onclick=async()=>{
  try{
    if(!$("baseline").value||!$("candidate").value)throw Error("请先完成两次运行。");
    if($("baseline").value===$("candidate").value)throw Error("请选择两条不同的运行记录。");
    const d=await api("/api/compare?baseline="+encodeURIComponent($("baseline").value)+"&candidate="+encodeURIComponent($("candidate").value));
    $("comparison").innerHTML='<p>'+escapeHTML(d.reason)+'</p><p>基线 '+badge(d.baseline.gate)+' → 候选 '+badge(d.candidate.gate)+(d.regression?' <strong>检测到门控退化</strong>':"")+'</p><table><thead><tr><th>指标</th><th>基线</th><th>候选</th><th>变化</th></tr></thead><tbody>'+d.metrics.map(m=>'<tr><td>'+escapeHTML({steps:"步骤",total_tokens:"Token",elapsed_seconds:"耗时 / 秒"}[m.name])+'</td><td>'+escapeHTML(m.baseline??"—")+'</td><td>'+escapeHTML(m.candidate??"—")+'</td><td>'+escapeHTML(m.delta??"—")+'</td></tr>').join("")+'</tbody></table>';
  }catch(e){notify(e.message);}
};
(async()=>{
  try{
    config=await api("/api/config");
    const env=config.environment;
    $("health").innerHTML='<div class="health-row">Docker '+badge(env.docker.ok?"passed":"error")+'</div><div class="health-row">DeepSeek 密钥 '+(env.deepseek_key_present?"已配置":"未配置")+' · OpenAI 密钥 '+(env.api_key_present?"已配置":"未配置")+'</div><div class="health-row">模型 SDK '+(env.sdk?"已安装":"未安装")+'</div>';
    if(!env.docker.ok)notify("Docker 尚未就绪。请启动 Docker Desktop（Linux 容器）并执行 docker pull python:3.12-slim，再刷新页面。");
    $("task").innerHTML=config.tasks.filter(t=>t.valid).map(t=>'<option value="'+escapeHTML(t.id)+'">'+escapeHTML(t.name)+'</option>').join("");
    if(config.tasks.some(t=>t.id==="slugify"&&t.valid))$("task").value="slugify";
    $("launch").disabled=!$("task").options.length;
    $("provider").value=env.provider;$("provider").onchange();modeChanged();
    const hash=location.hash.slice(1);if(/^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$/.test(hash))selected=hash;
    await refresh();setInterval(refresh,1500);
  }catch(e){notify("启动失败："+e.message);$("launch").disabled=true;}
})();
