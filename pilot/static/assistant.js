// Keep each assistant inside its task. Formal actions always use the original form.
(() => {
  "use strict";
  const writable = {
    support_return: ["要求补件", "提交后学生才能在这条需求下补交资料。"],
    support_reply: ["回复办理进展", "回复后仍由中心跟进，资源落实需要单独登记。"],
    support_month_review: ["月报审批意见", "只带入评语，审批结果由你决定。"],
  };

  const textNode = (tag, text, className) => {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  const button = (text, className) => {
    const node = textNode("button", text, className);
    node.type = "button";
    return node;
  };

  // The text may already contain the teacher's changes. Detach only the suggestion.
  function showBinding(token) {
    const note = token.form?.querySelector("textarea[name=note]");
    if (!note || token.form.querySelector("[data-detach]")) return;
    const line = textNode("div", "", "as-binding");
    const detach = button("转为手动填写", "as-text");
    detach.dataset.detach = "";
    detach.addEventListener("click", () => {
      if (!window.confirm("保留当前文字并解除与助手建议的关联？请自行核实内容后提交。")) return;
      token.remove();
      line.remove();
      note.focus();
    });
    line.append(textNode("span", "已带入助手草稿，尚未提交。"), detach);
    note.after(line);
  }

  function setSplit(form, enabled) {
    form.classList.toggle("as-split", enabled);
    const split = form.querySelector("[data-split]");
    split.setAttribute("aria-pressed", String(enabled));
    split.querySelector("span").textContent = enabled ? "恢复单列" : "并排核对";
  }

  function mount(form, index) {
    const find = selector => form.querySelector(selector);
    const toggle = find("[data-op=inspect]");
    const panel = find("[data-panel]");
    const action = find("[data-op=apply]");
    const field = find("[data-draft]");
    const question = find("[data-question]");
    const source = find("[data-source]");
    const quote = find("[data-quote]");
    const {kind, id, version} = form.dataset;
    const edits = new Map();
    const saved = new Map();
    let data;
    let selected;
    let pending;
    let stale = false;
    let originalQuestion = "";

    panel.id = "assistant-panel-" + index;
    toggle.setAttribute("aria-controls", panel.id);
    const split = find("[data-split]");
    const workspace = find(".as-workspace");
    workspace.id = panel.id + "-work";
    split.setAttribute("aria-controls", workspace.id);
    split.addEventListener("click", () => {
      const enabled = !form.classList.contains("as-split");
      const existing = document.querySelector(".assistant.as-split");
      if (existing) setSplit(existing, false);
      if (enabled) setSplit(form, true);
      form.scrollIntoView({block: "start"});
    });
    form.addEventListener("keydown", event => {
      if (event.key !== "Escape" || !form.classList.contains("as-split")) return;
      setSplit(form, false);
      split.focus();
    });
    const chapter = form.closest("details.chapter");
    chapter?.addEventListener("toggle", () => {
      if (!chapter.open) setSplit(form, false);
    });
    find("[data-jump-draft]").addEventListener("click", () => {
      field.focus({preventScroll: true});
      find("[data-editor]").scrollIntoView({block: "start"});
    });
    const task = form.closest(".task");
    if (task?.querySelector("details.action")) {
      const jump = find("[data-jump-form]");
      jump.hidden = false;
      jump.addEventListener("click", () => {
        const original = task.querySelector("details.action[open]") || task.querySelector("details.action");
        original.open = true;
        original.querySelector("summary").focus({preventScroll: true});
        original.scrollIntoView({block: "start"});
      });
    }
    form.addEventListener("submit", event => {
      event.preventDefault();
      event.stopImmediatePropagation();
    }, true);
    form.hidden = false;

    function dirty() {
      const unsaved = [...edits].some(([key, text]) => saved.get(key) !== text);
      if (unsaved || (question && question.value !== originalQuestion)) {
        form.dataset.dirty = "true"; // app.js warns before navigating away.
      } else delete form.dataset.dirty;
    }

    function setMessage(node, message, error = false) {
      node.textContent = message || "";
      node.classList.toggle("attention", error);
    }

    function showSource(id, row) {
      const record = data.sources.find(entry => String(entry.id) === String(id));
      if (!record) return;
      source.value = String(record.id);
      quote.replaceChildren();
      const pos = row?.quote ? record.text.indexOf(row.quote) : -1;
      if (pos !== -1) {
        const marked = textNode("mark", row.quote);
        quote.append(record.text.slice(0, pos), marked, record.text.slice(pos + row.quote.length));
        quote.scrollTop = marked.offsetTop - 35;
      } else {
        quote.textContent = record.text;
        quote.scrollTop = 0;
      }
      for (const btn of form.querySelectorAll("button[data-check]")) {
        btn.setAttribute("aria-pressed", String(data.checks[Number(btn.dataset.check)] === row));
      }
    }

    function showEvidence() {
      const rows = find("[data-checks]");
      rows.replaceChildren();
      source.replaceChildren(...data.sources.map(s => new Option(s.label, s.id)));
      find("[data-evidence]").hidden = !data.sources.length;
      let first;
      data.checks.forEach((check, i) => {
        const linked = data.sources.some(s => String(s.id) === String(check.source));
        const row = linked ? button("", "as-row") : textNode("div", "", "as-row");
        row.append(textNode("strong", check.label), textNode("span", check.value, "as-value"));
        const state = textNode("span", check.state, "as-state");
        if (/待|未|冲突|变更|差异|无法|自述|不足/.test(check.state)) state.classList.add("as-flag");
        row.append(state);
        if (linked) {
          first ??= check;
          row.dataset.check = i;
          row.append(textNode("span", "查原文", "as-ref"));
          row.addEventListener("click", () => {
            showSource(check.source, check);
            quote.scrollIntoView({block: "nearest"});
          });
        }
        rows.append(row);
      });
      if (data.sources.length) showSource(first?.source ?? data.sources.at(-1).id, first);
    }
    source.addEventListener("change", () => showSource(source.value));

    function choose(draft) {
      selected = draft;
      const target = Object.hasOwn(writable, draft.action) && writable[draft.action];
      const heading = target ? "给学生的草稿" : kind === "pitch" ? "会前提纲" : "指导笔记";
      find("[data-heading]").textContent = heading;
      find("[data-draft-label]").textContent = heading + " · " + draft.label;
      for (const mode of form.querySelectorAll("[data-mode]")) {
        mode.setAttribute("aria-pressed", String(mode.dataset.mode === draft.action));
      }
      field.value = edits.get(draft.action) ?? draft.text;
      field.dataset.action = draft.action;
      action.hidden = !target;
      if (target) action.textContent = "带入「" + target[0] + "」";
      find("[data-op=copy]").hidden = !!target;
      find("[data-note]").textContent = target
        ? target[1] + " 带入后请核对，再用原表单提交。"
        : "仅供自己参考，离开页面前请复制保存。不会写入正式决定。";
      setMessage(find("[data-feedback]"), edits.has(draft.action) ? "已保留你的修改。" : "");
    }

    function showDrafts() {
      const modes = find("[data-modes]");
      modes.replaceChildren();
      modes.hidden = data.drafts.length < 2;
      find("[data-editor]").hidden = !data.drafts.length;
      find("[data-jump-draft]").hidden = !data.drafts.length;
      for (const draft of data.drafts) {
        const mode = button(draft.label);
        mode.dataset.mode = draft.action;
        mode.addEventListener("click", () => choose(draft));
        modes.append(mode);
      }
      if (data.drafts.length) choose(data.drafts.find(d => d.action === selected?.action) ?? data.drafts[0]);
    }

    field.addEventListener("input", () => {
      if (field.value === selected.text) edits.delete(selected.action);
      else edits.set(selected.action, field.value);
      setMessage(find("[data-feedback]"), "");
      dirty();
    });
    find("[data-revert]").addEventListener("click", () => {
      if (field.value !== selected.text && !window.confirm("确定用助手的建议替换当前草稿？")) return;
      edits.delete(selected.action);
      choose(selected);
      dirty();
      field.focus();
    });
    find("[data-op=copy]").addEventListener("click", async () => {
      const result = find("[data-feedback]");
      if (!field.value.trim()) return setMessage(result, "请先填写笔记。", true);
      const copied = field.value;
      try {
        await navigator.clipboard.writeText(copied);
        if (field.value === copied) {
          saved.set(selected.action, copied);
          dirty();
          setMessage(result, "笔记已复制。");
        }
      } catch {
        field.focus();
        field.select();
        setMessage(result, "已选中文字，请手动复制。");
      }
    });

    function showWatches(op, sent) {
      const prior = data.watches.filter(watch => watch.previous);
      find("[data-prior]").hidden = !prior.length;
      find("[data-prior] ul").replaceChildren(...prior.map(watch => textNode("li", watch.question)));
      const list = find("[data-watches]");
      list.replaceChildren();
      const current = data.watches.find(watch => watch.current);
      for (const item of data.watches) {
        const li = document.createElement("li");
        const end = button("结束跟进", "as-text");
        end.dataset.op = "unwatch";
        end.addEventListener("click", () => {
          if (window.confirm("结束对这条问题的个人跟进？")) request("unwatch", {watch_id: item.id});
        });
        li.append(textNode("small", item.label), textNode("p", item.question), end);
        list.append(li);
      }
      if ((op === "watch" && sent.question === question.value.trim()) || question.value === originalQuestion) {
        originalQuestion = question.value = current?.question || data.watch_suggestion || "";
      }
      find("[data-op=watch]").textContent = current ? "更新关注问题" : "关注下月进展";
      dirty();
      const message = op === "watch" ? "已加入个人跟进。" : op === "unwatch" ? "已结束本条跟进。" : "";
      setMessage(find("[data-watch-feedback]"), message);
    }
    if (question) {
      question.addEventListener("input", dirty);
      // A chat reply can be edited here. Saving remains an explicit, private action.
      form.addEventListener("prepare-followup", async (event) => {
        const suggested = event.detail.trim();
        if (panel.hidden) toggle.click();
        if (pending) await new Promise(resolve => form.addEventListener("inspection-ready", resolve, {once:true}));
        if (!data || stale) { form.scrollIntoView({block:"center"}); return; }
        if (suggested && suggested.length <= question.maxLength &&
            (!question.value || window.confirm("用这段建议替换跟进编辑框里的文字？保存前可以继续修改。"))) {
          question.value = suggested;
          dirty();
        }
        question.focus({preventScroll:true});
        question.scrollIntoView({block:"center"});
      });
      find("[data-op=watch]").addEventListener("click", () => {
        if (!question.value.trim()) {
          setMessage(find("[data-watch-feedback]"), "请填写下次想核实的问题。", true);
          return question.focus();
        }
        const current = data.watches.find(watch => watch.current);
        if (current) {
          if (current.question === question.value.trim()) {
            return setMessage(find("[data-watch-feedback]"), "这条问题已经在跟进中。");
          }
          if (!window.confirm("确定替换这份月报已关注的问题吗？")) return;
        }
        request("watch", {question: question.value.trim()});
      });
    }

    // Resolve only an allowlisted field in this task. Never choose an outcome or submit.
    function bringIntoForm(key) {
      const target = task && Array.from(task.querySelectorAll(".action-form"))
        .find(entry => entry.elements.namedItem("action")?.value === key);
      const note = target?.querySelector("textarea[name=note]");
      const feedback = find("[data-feedback]");
      if (!note || selected.action !== key || !Object.hasOwn(writable, key)) {
        return setMessage(feedback, "办理入口已变化，请刷新页面重新核对。", true);
      }
      if (!field.value.trim()) return setMessage(feedback, "草稿不能为空。", true);
      if (note.value && note.value !== field.value && !window.confirm("办理表单中已有文字，确定用当前草稿替换吗？")) return;
      let binding = target.elements.namedItem("assistant_token");
      if (!binding) {
        binding = document.createElement("input");
        binding.type = "hidden";
        binding.name = "assistant_token";
        target.append(binding);
      }
      binding.value = data.token;
      showBinding(binding);
      note.value = field.value;
      note.dispatchEvent(new Event("input", {bubbles: true}));
      target.closest("details").open = true;
      saved.set(key, field.value);
      dirty();
      setMessage(feedback, "已带入，尚未提交。");
      note.focus({preventScroll: true});
      target.scrollIntoView({block: "center"});
    }
    action.addEventListener("click", () => {
      if (!field.value.trim()) {
        setMessage(find("[data-feedback]"), "请先填写草稿。", true);
        return field.focus();
      }
      request("apply", {action: selected.action});
    });

    function display(result, op, sent) {
      data = result;
      find("[data-body]").hidden = false;
      const model = data.engine === "model";
      const engine = find("[data-engine]");
      engine.textContent = model ? "模型分析 · 请核对" : "规则核对";
      engine.classList.toggle("as-model", model);
      setMessage(find("[data-message]"), data.message || (!data.can_generate ? "模型未启用，当前按规则整理。" : ""));
      find("[data-title]").textContent = data.title;
      find("[data-summary]").textContent = data.summary;
      showEvidence();
      showDrafts();
      if (question) showWatches(op, sent);
    }

    function busy(state) {
      for (const control of form.querySelectorAll("[data-op]:not([data-op=inspect],[data-op=copy]), [data-mode]")) {
        control.disabled = state || stale;
      }
    }
    async function request(op, args = {}) {
      if (pending || stale) return;
      pending = new AbortController();
      const timer = setTimeout(() => pending.abort(), 15000);
      const status = find("[data-status]");
      const feedback = op === "apply" ? find("[data-feedback]") :
        ["watch", "unwatch"].includes(op) ? find("[data-watch-feedback]") : status;
      const message = op === "inspect" ? "正在核对原文…" : op === "apply" ? "正在核对材料版本…" : "正在更新个人跟进…";
      setMessage(status, "");
      setMessage(feedback, message);
      busy(true);
      try {
        const body = new URLSearchParams({
          csrfmiddlewaretoken: find("[name=csrfmiddlewaretoken]").value,
          kind, id, version, op, ...args,
        });
        if (data?.token) body.set("token", data.token);
        const response = await fetch(form.action, {
          method: "POST", body, signal: pending.signal, mode: "same-origin", cache: "no-store",
        });
        const result = await response.json().catch(() => null);
        if (!response.ok || !result || result.error) {
          const denied = response.redirected || [401, 403, 404].includes(response.status);
          stale = denied || response.status === 409;
          if (denied) {
            setSplit(form, false);
            find("[data-body]").hidden = true;
          }
          const fallback = stale ? "登录状态、权限或材料已更新，请刷新页面重新核对。" : "助手暂不可用，请使用原表单。";
          setMessage(denied ? status : feedback, result?.error || fallback, true);
          if (stale && feedback !== status) setMessage(status, result?.error || fallback, true);
          return;
        }
        setMessage(feedback, "");
        if (op === "apply") {
          if (result.ok) bringIntoForm(args.action);
          else setMessage(feedback, "材料版本未通过核对，未带入草稿。", true);
        } else {
          display(result, op, args);
        }
      } catch (error) {
        const reason = error.name === "AbortError" ? "等待超时" : "助手连接失败";
        setMessage(feedback, reason + "。请稍后重试，或直接用原表单办理。", true);
      } finally {
        clearTimeout(timer);
        pending = null;
        busy(false);
        form.dispatchEvent(new Event("inspection-ready"));
      }
    }

    toggle.addEventListener("click", () => {
      panel.hidden = !panel.hidden;
      if (panel.hidden) setSplit(form, false);
      toggle.setAttribute("aria-expanded", String(!panel.hidden));
      find("[data-toggle-text]").textContent = panel.hidden ? (data ? "展开核对" : "开始核对") : "收起";
      if (!panel.hidden && !data) request("inspect");
    });
  }
  document.querySelectorAll(".action-form input[name=assistant_token]").forEach(showBinding);
  document.addEventListener("draft-bound", event => showBinding(event.target));
  document.querySelectorAll("[data-assistant]").forEach(mount);
})();
