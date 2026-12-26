// Native links, forms and disclosures handle navigation even with scripts disabled.
(() => {
  "use strict";
  const qs = (selector, root = document) => root.querySelector(selector);
  const all = (selector, root = document) => root.querySelectorAll(selector);
  const menu = qs(".menu");
  const handleHash = () => {
    const target = document.getElementById(location.hash.slice(1));
    if (!target) return;
    if (target.matches(".task")) {
      const first = qs("details", target);
      if (first) first.open = true;
      target.scrollIntoView({ block: "start" });
    }
    if (target.matches("#create")) qs("input[name=title]", target)?.focus();
    if (target.matches(".chapter")) {
      target.open = true;
      qs("summary", target).focus({preventScroll: true});
      target.scrollIntoView({block: "start"});
    }
  };
  window.addEventListener("hashchange", handleHash);
  if (location.hash) handleHash();

  document.addEventListener("click", (event) => {
    if (menu?.open && !menu.contains(event.target)) menu.open = false;
    const localLink = event.target.closest("a[href^='#']");
    if (localLink?.hash && localLink.hash === location.hash) handleHash();
    if (event.target.closest("[data-close-create]")) {
      event.preventDefault();
      document.getElementById("create").classList.remove("visible");
      history.replaceState(null, "", location.pathname + location.search);
      qs("[data-create]")?.focus();
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    for (const disclosure of all(".menu[open], .password-help[open]")) {
      disclosure.open = false;
      qs("summary", disclosure).focus();
    }
  });

  for (const toggle of all(".show-password")) {
    toggle.hidden = false;
    toggle.addEventListener("click", () => {
      const input = document.getElementById(toggle.getAttribute("aria-controls"));
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      toggle.setAttribute("aria-pressed", String(show));
      toggle.setAttribute("aria-label", show ? "隐藏密码" : "显示密码");
    });
  }
  for (const printer of all("[data-print]")) {
    printer.hidden = false;
    printer.addEventListener("click", () => window.print());
  }
  for (const button of all("[data-copy]")) {
    if (!navigator.clipboard) continue;
    button.hidden = false;
    button.addEventListener("click", async () => {
      const text = document.getElementById(button.dataset.copy).innerText;
      try {
        await navigator.clipboard.writeText(text);
        qs("#copy-status").innerText = "已复制，请通过私密渠道交给账号本人。";
      } catch {
        qs("#copy-status").innerText = "浏览器未允许复制，请手动选择上方信息。";
      }
    });
  }

  for (const input of all("input[type=file]")) {
    const picker = document.createElement("div");
    picker.className = "file-picker";
    const select = document.createElement("span");
    select.textContent = "选择文件";
    const fileName = document.createElement("span");
    fileName.textContent = "未选择文件";
    picker.setAttribute("aria-hidden", "true");
    picker.append(select, fileName);
    const shell = document.createElement("div");
    shell.className = "upload";
    input.before(shell);
    shell.append(input, picker);
    input.addEventListener("change", () => {
      const file = input.files[0];
      fileName.textContent = file ? file.name : "未选择文件";
      input.setCustomValidity(!file ? "" : file.size > 12 * 1024 * 1024 ?
        "文件超过 12 MB，请压缩后上传。" : !file.size ? "请选择非空文件。" : "");
      if (!input.validity.valid) input.reportValidity();
    });
  }
  for (const form of all("form[method=post]")) {
    if (form.matches(".action-form")) {
      form.addEventListener("input", () => { form.dataset.dirty = "true"; });
      const decision = qs("select[name=decision]", form);
      const next = qs("input[name=next_due_on]", form);
      if (decision && next) {
        const refresh = () => {
          next.required = decision.value === "extend";
          next.closest(".field").hidden = !next.required;
          next.disabled = !next.required;
          const small = qs("label small", next.closest(".field"));
          if (small) small.hidden = next.required;
        };
        decision.addEventListener("change", refresh);
        refresh();
      }
    }
    form.addEventListener("submit", (event) => {
      const submit = event.submitter;
      const prompt = submit?.dataset.confirm || form.dataset.confirm;
      if (form.getAttribute("aria-busy") === "true") {
        event.preventDefault();
        return;
      }
      const otherDirty = Array.from(all("form[data-dirty]")).some(other => other !== form);
      if (otherDirty && !window.confirm("还有未保存的填写内容。继续操作会丢弃这些修改，确定继续吗？")) {
        event.preventDefault();
        return;
      }
      if (prompt && !window.confirm(prompt)) {
        event.preventDefault();
        return;
      }
      form.setAttribute("aria-busy", "true");
      // Disabling a named submitter here would remove its value from the POST.
      if (submit) submit.setAttribute("aria-disabled", "true");
      for (const item of all("form[data-dirty]")) delete item.dataset.dirty;
    });
  }
  window.addEventListener("beforeunload", (event) => {
    if (qs("form[data-dirty]")) {
      event.preventDefault();
      event.returnValue = true;
    }
  });
  window.addEventListener("pageshow", () => {
    for (const form of all("form[aria-busy]")) {
      form.removeAttribute("aria-busy");
      qs("[aria-disabled]", form)?.removeAttribute("aria-disabled");
    }
  });
  const error = qs("[aria-invalid=true], .has-error .notice, #login-error") || qs("#action-error");
  if (error) {
    if (!error.matches("input,select,textarea")) error.tabIndex = -1;
    error.focus({ preventScroll: true });
    error.scrollIntoView({ block: "center" });
  }
})();
