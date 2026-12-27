/* A single conversation rail follows the active matter. All actions stay in the original forms. */
(() => {
  "use strict";
  const rail = document.querySelector("#dialogue");
  if (!rail || !window.fetch || !window.TextDecoder) return;
  const find = selector => rail.querySelector(selector);
  const text = (tag, value, cls) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    n.textContent = value;
    return n;
  };
  const button = (label, cls, click) => {
    const b = text("button", label, cls);
    b.type = "button";
    b.addEventListener("click", click);
    return b;
  };
  const student = rail.dataset.role === "student";
  const project = rail.dataset.home === "project";
  const mobile = matchMedia("(max-width: 59rem)");
  const launch = document.querySelector(".chat-launch");
  const input = find("[data-input]");
  const log = find("[data-transcript]");
  const viewport = find(".chat-scroll");
  const context = find("[data-context]");
  const send = find(".chat-send");
  const stop = find(".chat-stop");
  const error = find("[data-chat-error]");
  const reset = find("[data-clear]");
  const bottom = find(".chat-bottom");
  const status = find("[data-chat-status]");
  const routingHint = student ? "按阶段查资料" : "自动识别需求";
  // Keep edited handoffs in this page only. Each turn has its own server-issued ID.
  const handoffs = new Map();
  const slots = [];
  const openers = [...document.querySelectorAll("[data-discuss]")];
  let current, inflight, previous, collapsed = mobile.matches || !project;
  let sticky = true;
  function scroll(force = false) {
    if (force || sticky) viewport.scrollTop = viewport.scrollHeight;
    if (force) sticky = true;
  }
  viewport.addEventListener("scroll", () => {
    sticky = viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight < 52;
    bottom.hidden = sticky;
  });
  bottom.onclick = () => scroll(true);
  function controls() {
    send.disabled = !current?.cursor || !input.value.trim() || !!inflight;
    send.hidden = !stop.hidden;
    reset.disabled = !!inflight || !current?.turns?.length;
    log.querySelectorAll("button[data-mutate]").forEach(el => { el.disabled = !!inflight; });
  }
  function resize() {
    input.rows = 2;
    while (input.rows < 6 && input.clientHeight && input.scrollHeight > input.clientHeight + 3) input.rows++;
    controls();
  }
  function setError(message = "") {
    error.hidden = !message;
    error.querySelector("span").textContent = message;
  }
  function cancel() {
    inflight?.abort();
    inflight = null;
    stop.hidden = true;
    status.textContent = "";
    controls();
  }
  function begin() {
    cancel();
    setError();
    inflight = new AbortController();
    controls();
    return inflight;
  }
  async function api(op, args, ctrl) {
    const body = new URLSearchParams({
      csrfmiddlewaretoken: find("[name=csrfmiddlewaretoken]").value,
      op, kind: current.kind, target: current.target, version: rail.dataset.version,
      cursor: current.cursor || "", ...args,
    });
    const response = await fetch(rail.dataset.url, {method:"POST", body, signal:ctrl.signal});
    if (response.redirected || !response.headers.get("Content-Type")?.includes("json"))
      throw Object.assign(Error("页面已过期，请刷新后再试。"),{expired:true});
    if (!response.ok) {
      const reason = Error((await response.json()).error || "请求失败，请重试。");
      reason.expired = [401,403,404,409].includes(response.status);
      throw reason;
    }
    return op === "ask" ? response : response.json();
  }
  function failed(e) {
    if (e.expired) {current.cursor=null;current.turns=[];log.replaceChildren();}
    setError(e instanceof TypeError ? "连接中断，请核对网络后重试。" : e.message);
  }
  function intro() {
    const box = text("div", "", "chat-intro");
    const symbol = find(".chat-head img").cloneNode();
    symbol.width = symbol.height = 42;
    const heading = student ? "办到哪一步了？" : project ? "一起看看这件事" : "今天，先忙哪一件？";
    const sub = student ? "按当前阶段查材料、格式和校内规定" :
      project ? "从当前事项的资料里核对细节，或起草一段文字" : "根据你有权查看的项目，整理工作安排";
    box.append(symbol, text("h3",heading),text("p",sub));
    for (const prompt of current.prompts) {
      const b = button(prompt,"suggestion",() => ask(prompt));
      b.append(text("span","↗"));
      box.append(b);
    }
    log.append(box);
  }
  // Treat every model, document and user string as untrusted plain text.
  function format(el, value) {
    el.replaceChildren();
    for (const line of value.split("\n")) {
      const row = text(/^#{1,4} /.test(line) ? "strong" : "div","");
      const parts = line.replace(/^#{1,4} /,"").replace(/^\s*[-*] /,"• ").split(/(\*\*[^*]+\*\*|\x60[^\x60]+\x60)/g);
      for (const part of parts) {
        if (part.startsWith("**") && part.endsWith("**") && part.length > 4) row.append(text("strong",part.slice(2,-2)));
        else if (part.startsWith("\x60") && part.length > 2 && part.endsWith("\x60")) row.append(text("code",part.slice(1,-1)));
        else row.append(part);
      }
      if (!line) row.className="chat-break";
      el.append(row);
    }
  }
  function sources(refs) {
    const details = text("details","","chat-refs");
    details.append(text("summary","查看依据 · "+refs.length+" 条"));
    refs.forEach((ref,i) => {
      const part = text("div","","chat-ref");
      part.append(text("strong","["+(i+1)+"] "+ref.label),text("p",ref.text));
      details.append(part);
    });
    return details;
  }
  function action(label,handler,cls = "chat-text") {
    const b = button(label,cls,handler);
    b.dataset.mutate = "";
    return b;
  }
  function disclose(reply, turn) {
    const target=reply.querySelector(".handoff");
    if (target) {target.remove(); return;}
    const card=text("div","","handoff");
    const field=text("textarea","");
    field.setAttribute("aria-label","转给老师的问题");
    field.value=handoffs.get(turn.id) ?? turn.question;
    field.addEventListener("input",()=>handoffs.set(turn.id,field.value));
    field.maxLength=2000;
    field.rows=3;
    const submit=action("确认转交", async () => {
      if (!field.value.trim()) return field.focus();
      const slot=current,ctrl=begin();
      try {
        const data=await api("escalate",{turn:turn.id,question:field.value},ctrl);
        if(ctrl !== inflight) return;
        slot.cursor=data.cursor;
        turn.sent=true;
        handoffs.delete(turn.id);
        render();
        status.textContent="已转交，请在工作台查看答复。";
      } catch(e) { if(ctrl === inflight) failed(e); }
      finally { if(ctrl === inflight) finish(); }
    },"chat-primary");
    card.append(text("strong","发给"+turn.recipient),text("p","只转交下面的问题。已提交的项目可关联查看，草稿和对话记录不会转交。"),
      field,submit,button("取消","chat-text",()=>{handoffs.delete(turn.id);card.remove();}));
    reply.append(card);
    field.focus({preventScroll:true});
    scroll(true);
  }
  async function applyDraft(turn) {
    const slot=current;
    const group=slot.button?.closest(".task");
    const form=group && [...group.querySelectorAll(".action-form")].find(f=>f.elements.namedItem("action").value===turn.draft.action);
    const field=form?.elements.namedItem("note");
    if(!field) { setError("本项暂不能带入，请先核对办理条件。"); return; }
    if(field.value && field.value!==turn.answer && !confirm("表单里已有内容，确认替换成这份草稿吗？")) return;
    const ctrl=begin(), before=field.value;
    try {
      const data=await api("apply",{turn:turn.id},ctrl);
      if (ctrl!==inflight) return;
      if(field.value!==before) throw Error("表单已修改，请核对后重新带入。");
      let binding=form.elements.namedItem("assistant_token");
      if(!binding){
        binding=document.createElement("input");
        binding.type="hidden";binding.name="assistant_token";form.append(binding);
      }
      binding.value=data.token;
      field.value=data.text;
      form.closest("details").open=true;
      binding.dispatchEvent(new CustomEvent("draft-bound",{bubbles:true}));
      field.dispatchEvent(new Event("input",{bubbles:true}));
      if (mobile.matches) hide();
      field.focus({preventScroll:true});
      field.scrollIntoView({block:"center"});
      status.textContent="已带入办理表单，请核对后手动提交。";
    } catch(e) { if(ctrl===inflight) failed(e); }
    finally { if(ctrl===inflight) finish(); }
  }
  function message(turn, last) {
    const reply=text("article","","chat-reply");
    const head=text("div",turn.agent,"reply-meta");
    head.append(text("span"," · "+turn.engine));
    const body=text("div","","chat-answer");
    format(body,turn.answer);
    reply.append(head);
    if(turn.notice) reply.append(text("p",turn.notice,"chat-warning"));
    if(turn.draft) reply.append(text("strong",turn.draft.label+" · 草稿","draft-tag"));
    reply.append(body);
    if(turn.references.length) reply.append(sources(turn.references));
    const tools=text("div","","reply-tools");
    if(turn.draft?.editable) tools.append(action("带入表单",()=>applyDraft(turn),"chat-primary"));
    if(current.kind==="month"){
      const panel=current.button?.closest(".task,.chapter")?.querySelector("[data-assistant]");
      if(panel) tools.append(action("下月跟进",()=>{
        if(mobile.matches)hide();
        panel.closest(".chapter")?.setAttribute("open","");
        panel.dispatchEvent(new CustomEvent("prepare-followup",{detail:turn.answer}));
      }));
    }
    const copy=button("复制","chat-text",async()=>{
      try {
        await navigator.clipboard.writeText(turn.answer);
        copy.textContent="已复制";
        setTimeout(()=>{copy.textContent="复制";},2000);
      } catch {
        const range=document.createRange();range.selectNodeContents(body);
        getSelection().removeAllRanges();getSelection().addRange(range);
        copy.textContent="已选中，请复制";
      }
    });
    tools.append(copy);
    if(last) tools.append(action("重新回答",()=>ask(turn.question)));
    if(turn.recipient) {
      if(turn.sent) tools.append(text("span","已转交 · 在工作台查看","chat-sent"));
      else tools.append(action("转给"+turn.recipient,()=>disclose(reply,turn)));
    }
    reply.append(tools);
    log.append(text("div",turn.question,"chat-user"),reply);
  }
  function render() {
    log.replaceChildren();
    if(!current.turns.length) intro();
    current.turns.forEach((t,i)=>message(t,i===current.turns.length-1));
    controls();
    scroll(true);
  }
  function finish() {
    inflight=null;
    stop.hidden=true;
    resize();
  }
  async function load() {
    const slot=current,ctrl=begin();
    slot.cursor=null;
    controls();
    log.replaceChildren(text("p","正在核对当前事项…","chat-wait"));
    find("[data-agent]").textContent=routingHint;
    find("[data-mode]").textContent="";
    find("[data-privacy]").textContent="";
    try {
      const data=await api("state",{},ctrl);
      if(ctrl!==inflight)return;
      Object.assign(slot,data);
      if (data.turns.length) find("[data-agent]").textContent=data.turns.at(-1).agent;
      find("[data-mode]").textContent=data.model || "资料检索";
      find("[data-privacy]").textContent=data.model ?
        "提问和相关摘录将发给模型服务，请核对回答。" : "未接入模型 API，当前仅按资料和流程指引回答。";
      render();
    } catch(e) {
      if(ctrl===inflight){log.replaceChildren();failed(e);}
    } finally {if(ctrl===inflight)finish();}
  }
  async function ask(value) {
    const question=value.trim();
    if(!question || !current.cursor || inflight)return;
    const slot=current,ctrl=begin();
    const draft=input.value;
    const typed=question===draft.trim();
    if(typed)input.value="";
    slot.unsent=input.value;
    slot.question=question;
    stop.hidden=false;
    resize();
    log.querySelector(".chat-intro")?.remove();
    const label=text("div","正在核对…","reply-meta");
    const body=text("div","","chat-answer is-writing");
    const pending=text("article","","chat-reply");
    pending.append(label,body);
    log.append(text("div",question,"chat-user"),pending);
    scroll(true);
    let buffer="", answer="", done=false;
    try {
      const response=await api("ask",{question},ctrl);
      const reader=response.body.getReader();
      const decoder=new TextDecoder();
      while(!done) {
        const part=await reader.read();
        if(ctrl!==inflight)return;
        if(part.done) throw Error("答复中断，请重新载入后重试。");
        buffer+=decoder.decode(part.value,{stream:true});
        const rows=buffer.split("\n");buffer=rows.pop();
        for(const row of rows) {
          const data=JSON.parse(row);
          if(data.event==="error") throw Object.assign(Error(data.message),{expired:true});
          if(data.event==="agent") {
            label.textContent=data.label;
            find("[data-agent]").textContent=data.label;
            status.textContent=data.label+"正在回答";
          }
          if(data.event==="delta") {
            answer+=data.text;
            body.textContent=answer;
            scroll();
          }
          if(data.event==="done") {
            slot.cursor=data.cursor;
            slot.turns.push(data.turn);
            slot.turns=slot.turns.slice(-12);
            slot.question="";
            done=true;
            const position=viewport.scrollTop, follow=sticky;
            render();
            if(!follow) viewport.scrollTop=position;
            status.textContent="回答完成";
          }
        }
      }
    } catch(e) {
      if(ctrl===inflight){
        if(!input.value)input.value=question;
        render();
        failed(e);
      }
    } finally {if(ctrl===inflight)finish();}
  }
  stop.onclick=async()=>{
    if(!input.value)input.value=current.question||"";
    const ctrl=begin();
    try {
      await api("cancel",{},ctrl);
    } catch(e) {
      if(ctrl!==inflight)return;
    }
    if(ctrl===inflight)load();
  };
  send.onclick=()=>ask(input.value);
  input.addEventListener("input",resize);
  input.onkeydown=e=>{
    if(e.key==="Enter" && !e.shiftKey && !e.isComposing && e.keyCode!==229 && !mobile.matches){
      e.preventDefault();ask(input.value);
    }
  };
  reset.onclick=async()=>{
    if(!confirm("清空本事项的对话？已带入的文字和转交老师的问题会保留。"))return;
    const ctrl=begin();
    try {
      const data=await api("clear",{},ctrl);
      if(ctrl!==inflight)return;
      current.turns.forEach(turn=>handoffs.delete(turn.id));
      current.turns=[];current.cursor=data.cursor;
      find("[data-agent]").textContent=routingHint;
      render();
      input.focus({preventScroll:true});
    } catch(e){if(ctrl===inflight)failed(e);}
    finally{if(ctrl===inflight)finish();}
  };
  error.querySelector("button").onclick=load;
  function select(slot) {
    if(!slot || current===slot)return;
    if(current) {
      current.unsent=input.value || (stop.hidden?"":current.question);
      current.turns=[];
      current.cursor=null;
    }
    cancel();
    current=slot;
    if(context)context.value=String(slots.indexOf(slot));
    slots.forEach(s=>s.button?.classList.toggle("is-current",s===slot));
    input.value=slot.unsent || "";
    resize();
    if(!collapsed)load();
  }
  // Size the rail to the visible space below the page heading. It grows as
  // the heading scrolls out of view, keeping the composer within reach.
  const layoutRoot=rail.closest(".with-chat");
  let scheduled=false;
  function fit() {
    scheduled=false;
    if (!layoutRoot || mobile.matches || collapsed) return;
    const top=Math.max(16, Math.round(layoutRoot.getBoundingClientRect().top));
    rail.style.setProperty("--rail-top",top+"px");
    if(sticky)scroll();
  }
  function scheduleFit(){
    if (!scheduled){scheduled=true;requestAnimationFrame(fit);}
  }
  window.addEventListener("scroll",scheduleFit,{passive:true});
  window.addEventListener("resize",scheduleFit);
  function layout() {
    rail.hidden=collapsed;
    launch.hidden=!collapsed || (!project && !mobile.matches);
    rail.closest(".with-chat")?.classList.toggle("chat-closed",collapsed);
    rail.classList.toggle("chat-overlay",!project || mobile.matches);
    const modal=!collapsed && mobile.matches;
    document.body.classList.toggle("chat-modal",modal);
    rail.setAttribute("role",modal?"dialog":"complementary");
    if(modal)rail.setAttribute("aria-modal","true");
    else rail.removeAttribute("aria-modal");
    let child=rail;
    while(child!==document.body) {
      for(const sibling of child.parentNode.children) {
        if(sibling===child)continue;
        if(modal && !sibling.inert){sibling.inert=true;sibling.dataset.chatInert="";}
        if(!modal && "chatInert" in sibling.dataset){sibling.inert=false;delete sibling.dataset.chatInert;}
      }
      child=child.parentNode;
    }
    fit();
    resize();
  }
  function show(origin) {
    previous=origin;
    // Restore the normal layout before focusing the composer, even if the
    // comparison belongs to a different task.
    layoutRoot?.querySelector(".as-split [data-split]")?.click();
    if(collapsed){
      collapsed=false;layout();
      if(!inflight)load();
    }
    fit();
    if(project && !mobile.matches && (rail.getBoundingClientRect().bottom>innerHeight || rail.getBoundingClientRect().top>innerHeight/2))
      rail.scrollIntoView({block:"start"});
    input.focus({preventScroll:true});
  }
  function hide() {
    collapsed=true;
    layout();
    (previous || launch).focus({preventScroll:true});
  }
  for(const trigger of document.querySelectorAll("[data-open-chat]")){
    trigger.hidden=false;
    trigger.onclick=()=>show(trigger);
  }
  find("[data-close-chat]").onclick=hide;
  rail.addEventListener("keydown",e=>{
    if(e.key==="Escape"){e.preventDefault();hide();}
  });
  mobile.addEventListener("change",()=>{if(!collapsed && mobile.matches)hide();else layout();});
  for(const trigger of openers){
    const {kind,target,name}=trigger.dataset;
    const slot={kind,target,name,button:trigger};
    slots.push(slot);
    trigger.hidden=false;
    const group=trigger.closest(".task,.chapter");
    trigger.onclick=()=>{select(slot);show(trigger);};
    group.addEventListener("focusin",()=>select(slot));
    group.addEventListener("toggle",e=>{
      if(e.target.open && e.target.matches(".action,.chapter") && !rail.contains(document.activeElement))select(slot);
    },true);
  }
  slots.push({kind:rail.dataset.home,target:"overview",name:"项目概览"});
  if(context){
    slots.forEach((slot,i)=>context.add(new Option(slot.name,String(i))));
    context.onchange=()=>{
      const slot=slots[Number(context.value)];
      select(slot);
      const group=slot.button?.closest(".task,.chapter");
      if(group?.matches("details.chapter"))group.open=true;
      if(!mobile.matches)group?.scrollIntoView({block:"start"});
    };
  }
  const fromHash=()=>slots.find(s=>s.button?.closest(".task,.chapter").id===location.hash.slice(1));
  window.addEventListener("hashchange",()=>select(fromHash()));
  layout();
  select(fromHash() || slots.find(s=>s.button?.closest(".task.has-error")) || slots.find(s=>s.button?.closest(".task")) || slots.at(-1));
})();
