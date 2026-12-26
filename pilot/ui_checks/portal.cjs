// Invoked from browser.py only. All data and credentials are synthetic, in a temporary directory.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { randomBytes } = require("node:crypto");
const baseURL = process.argv[2];
assert.match(baseURL, /^http:\/\/127\.0\.0\.1:\d+$/);

const day = (offset = 0) => new Date(Date.now() + 8 * 3600000 + offset * 86400000).toISOString().slice(0, 10);
const title = "节水工坊 · 项目申请";
const errors = [];

async function session(browser, width = 1366) {
  const context = await browser.newContext({
    baseURL, locale: "zh-CN", timezoneId: "Asia/Shanghai", reducedMotion: "reduce",
    viewport: { width, height: 860 },
  });
  const page = await context.newPage();
  page.setDefaultTimeout(9500);
  page.on("dialog", dialog => dialog.accept());
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", res => { if (res.status() >= 500) errors.push(res.url()); });
  return page;
}

async function expectText(page, text) {
  assert.ok((await page.locator("body").innerText()).includes(text), "Not visible on " + page.url() + " — " + text);
}

async function submit(page, button) {
  const [response] = await Promise.all([page.waitForNavigation({ waitUntil: "load" }), button.click()]);
  assert.ok(response?.ok(), "Unexpected form response at " + page.url() + " (" + response?.status() + ")");
}

async function fill(form, values) {
  for (const [name, value] of Object.entries(values)) {
    const field = form.locator("[name=" + name + "]");
    const type = await field.evaluate(input => input.tagName === "SELECT" ? "select" : input.type);
    if (type === "file") await field.setInputFiles(value);
    else if (type === "checkbox") await field.setChecked(value);
    else if (type === "select") await field.selectOption(value);
    else await field.fill(value);
  }
}

async function activate(page, username, code) {
  await page.goto("/activate/");
  const form = page.locator("main form.stack");
  const password = randomBytes(24).toString("hex");
  await fill(form, { username, code, new_password1: password, new_password2: password });
  await submit(page, form.locator("button[type=submit]"));
  assert.equal(page.url(), baseURL + "/");
  assert.equal(await page.locator('a[href="/kit/"],a[href="/demo/"],.demo-label').count(), 0);
  assert.ok(!(await page.locator("body").textContent()).includes("青芽"));
}

async function teacher(page, name) {
  const card = fs.readFileSync("center/" + name + ".txt", "utf8");
  await activate(page, card.match(/账号 (\S+)/)[1], card.match(/激活码 (\S+)/)[1]);
}

async function invite(center, page, username, name, role) {
  await center.goto("/accounts/");
  const form = center.locator("form[data-invite]");
  await fill(form, { username, name, role });
  await submit(center, form.locator("button[type=submit]"));
  await activate(page, username, await center.locator("code").innerText());
}

async function act(page, action, data = {}) {
  const form = page.locator(".action-form").filter({ has: page.locator('input[name=action][value="' + action + '"]') });
  assert.equal(await form.count(), 1, "Expected action " + action);
  if (!(await form.isVisible())) await form.locator("..").locator("summary").click();
  if (data.mentor) {
    assert.ok(!(await form.locator("select[name=mentor]").textContent()).includes("陈导师"));
  }
  await fill(form, data);
  await submit(page, form.locator("button[type=submit]"));
}

async function viewportCheck(page) {
  for (const width of [320, 390, 600, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 860 });
    const problems = await page.evaluate(() => {
      const failures = [];
      if (document.documentElement.scrollWidth > innerWidth) failures.push("overflow");
      const ids = Array.from(document.querySelectorAll("[id]"), el => el.id);
      if (new Set(ids).size !== ids.length) failures.push("duplicate id");
      for (const node of document.querySelectorAll("textarea,select,input:not([type=hidden])")) {
        if (!node.labels.length && !node.hasAttribute("aria-label")) failures.push("missing label " + node.name);
      }
      return failures;
    });
    assert.deepEqual(problems, [], page.url() + " at " + width + "px");
  }
}

async function demo(browser) {
  const page = await session(browser);
  await page.goto("/login/");
  await viewportCheck(page);
  await page.keyboard.press("Tab");
  assert.equal(await page.evaluate(() => document.activeElement.className), "skip");
  await page.goto("/demo/");
  assert.equal(await page.locator("button[name=username]").count(), 4);
  for (const seat of ["student", "mentor", "xiaoya", "wenhui"]) {
    await page.locator('button[value="demo.' + seat + '"]').click();
    await viewportCheck(page);
    await page.locator(".roster-row").filter({ hasText: "云帆" }).click();
    await viewportCheck(page);
    await page.locator('a[href="#archive-pitch"]').click();
    await page.locator("#archive-pitch[open] .records").waitFor({ state: "visible" });
    await page.locator("form.exit button").click();
  }
  await page.context().close();
}

// Additional branches use disposable demo projects only. Discover project IDs from the UI.
async function demoDecisions(browser) {
  const [s, x, w, m] = await Promise.all(["student","xiaoya","wenhui","mentor"].map(async seat => {
    const page = await session(browser, seat === "student" ? 375 : 1280);
    await page.goto("/demo/");
    await page.locator('button[value="demo.' + seat + '"]').click();
    return page;
  }));
  async function project(page, name) {
    await page.goto("/");
    await page.locator(".roster-row").filter({ hasText: name }).click();
    return new URL(page.url()).pathname;
  }
  async function advance(path, date) {
    await w.goto(path);
    await w.locator(".clock-panel summary").click();
    const form = w.locator(".clock-panel form");
    await fill(form, { date });
    await submit(w, form.locator("button"));
    await expectText(w, date);
  }
  async function meeting(path, date, decision, extra = {}) {
    await advance(path, date);
    await m.goto(path);
    await act(m,"life_review_schedule",{meeting_at:date+"T10:00",location:"报告厅"});
    await s.goto(path);
    await act(s,"life_review_confirm_student");
    await act(m,"life_review_confirm_mentor");
    await w.goto(path);
    await act(w,"life_review_organize");
    await m.goto(path);
    await act(m,"life_review_decide",{decision,rationale:"会议记录已核对", ...extra});
  }
  const actionCount = (page, key) => page.locator('input[name=action][value="' + key + '"]').count();
  const pitch=await project(x,"织光集");
  await act(x,"life_pitch_decide",{decision:"stop",rationale:"项目决定停止复评"});
  await s.goto(pitch);
  await expectText(s,"申请结束归档");
  assert.equal(await s.locator(".action-form").count(),0);

  const guidance=await project(w,"青芽");
  await act(w,"support_return",{note:"请说明场地规格"});
  await s.goto(guidance);
  await act(s,"support_supplement",{note:"20 人教室",attachment:"team.docx"});
  await w.goto(guidance);
  await expectText(w,"20 人教室");
  await m.goto(guidance);
  const shared=await m.locator('#files a[href^="/files/"]').first().getAttribute("href");
  assert.equal((await m.request.get(shared)).status(),200);
  await act(w,"support_withdraw",{note:"重新核对指导方向"});
  assert.equal((await m.request.get(shared)).status(),404);
  await m.goto(guidance);
  assert.equal(await actionCount(m,"support_feedback"),0);
  await meeting(guidance,"2026-07-10","extend",{next_due_on:"2026-08-10"});
  await expectText(m,"延期跟进");
  await w.goto(guidance);
  assert.equal(await actionCount(w,"life_close"),0);
  await meeting(guidance,"2026-08-10","incubate");
  await expectText(m,"孵化中");

  await project(w,"微光站");
  await act(w,"life_committee_decide",{decision:"decline",rationale:"先核对记录"});
  await expectText(w,"孵化中");
  await act(w,"life_committee_decide",{decision:"approve",rationale:"委员会确认准入"});
  await act(w,"life_angel_dates",{six_on:"2027-01-10",twelve_on:"2027-07-10"});
  await w.locator("#archive-funds summary").click();
  await expectText(w,"100,000 元");
  await expectText(w,"25,000 元");
  await expectText(w,"2%");

  const angel=await project(w,"云帆");
  assert.equal(await actionCount(w,"support_month_review"),0);
  assert.equal(await actionCount(w,"support_implement"),0);
  await act(w,"support_approve",{outcome:"approve",note:"允许使用场地"});
  await act(w,"support_implement",{note:"排期已落实"});
  await m.goto(angel);
  await act(m,"support_month_review",{outcome:"reject",note:"需要补充人数"});
  await s.goto(angel);
  await expectText(s,"需要补充人数");
  await act(s,"support_month_resubmit",{progress:"招募 12 人",next_steps:"跟进复访"});
  await m.goto(angel);
  await expectText(m,"招募 12 人");
  await act(m,"support_month_review",{outcome:"approve",note:"数据已更新"});
  await meeting(angel,"2027-01-10","continue");
  await expectText(m,"天使投资阶段");
  await meeting(angel,"2027-07-10","graduate");
  await w.goto(angel);
  await act(w,"life_close",{check_note:"最终核对完成"});
  await s.goto(angel);
  await expectText(s,"结项回执");
  await Promise.all([s,x,w,m].map(page=>page.context().close()));
  console.log("Pitch archive, withdrawal, extension, committee, monthly revision and two angel reviews passed.");
}

async function journey(browser) {
  const [x, w, s, m, other] = await Promise.all([1366, 1366, 390, 1280, 375].map(width => session(browser, width)));
  await teacher(x, "xiaoya");
  await teacher(w, "wenhui");
  await invite(x, s, "check.student", "许同学", "student");
  await invite(x, m, "check.mentor", "王老师", "mentor");
  await invite(w, other, "check.other", "另一位学生", "student");
  await s.locator("#project-title").fill(title);
  await submit(s, s.locator(".create-form button"));
  const project = new URL(s.url()).pathname;
  const kit = s.waitForEvent("download");
  await s.locator('a[href="/templates/"]').click();
  assert.match((await kit).suggestedFilename(), /空白模板/);
  await act(s, "life_save_draft", { support: "预约场地和导师", ppt: "application.pptx", team: "team.docx" });
  assert.equal((await x.goto(project)).status(), 404);
  await s.reload();
  await act(s, "life_submit");
  assert.equal((await other.goto(project)).status(), 404);
  await x.goto("/?q=" + encodeURIComponent("节水"));
  await x.locator(".roster-row").click();
  const file = await x.locator('#files a[href^="/files/"]').first().getAttribute("href");
  assert.equal((await other.request.get(file)).status(), 404);
  assert.equal((await x.request.get(file)).status(), 200);
  await act(x, "assign_project_mentor", { mentor: { index: 1 } });
  await act(x, "life_schedule_pitch", { meeting_at: day(-1) + "T12:00", location: "路演厅" });
  await act(x, "life_pitch_decide", { decision: "revise", rationale: "请补入测量结果" });
  await s.goto(project);
  await expectText(s, "请补入测量结果");
  await act(s, "life_submit_revision", { note: "测量结果", material: "team.docx" });
  await x.goto(project);
  await act(x, "life_schedule_pitch", { meeting_at: day(-1) + "T13:30" });
  await act(x, "life_pitch_decide", { decision: "pass", rationale: "测量确认" });
  await s.goto(project);
  await act(s, "life_submit_signing", { roadmap: "team.docx", members: "team.docx", budget: "team.docx" });
  await w.goto(project);
  await act(w, "life_return_signing", { reason: "更正金额" });
  await s.goto(project);
  await expectText(s, "更正金额");
  await act(s, "life_correct_signing", { budget: "team.docx" });
  await w.goto(project);
  await act(w, "life_register_contract", { signed: true, contract_date: day(-100) });
  await s.goto(project);
  await act(s, "support_save_draft", { category: "mentor", subject: "设备标定", description: "请检查误差", attachment: "team.docx" });
  await act(s, "support_submit");
  await w.goto(project);
  await act(w, "support_assign", { note: "分析标定记录", mentor: { index: 1 }, share_attachment: true });
  await m.goto(project);
  await act(m, "support_feedback", { note: "记录温度" });
  await w.goto(project);
  await expectText(w, "记录温度");
  await act(w, "support_reply", { note: "已经预约" });
  await act(w, "support_implement", { note: "设备已到位" });
  await s.goto(project);
  await expectText(s, "设备已到位");
  await act(s, "support_month_submit", { month: day().slice(0, 7), progress: "标定完成", next_steps: "补测" });
  await m.goto(project);
  await act(m, "life_review_schedule", { meeting_at: day(-1) + "T15:00", location: "创新楼" });
  await s.goto(project);
  await expectText(s, "创新楼");
  // Confirm concurrently. Both screens have the same proposal but the project revision will change.
  await Promise.all([act(s, "life_review_confirm_student"), act(m, "life_review_confirm_mentor")]);
  await w.goto(project);
  await act(w, "life_review_organize");
  await m.goto(project);
  await act(m, "life_review_decide", { decision: "graduate", rationale: "完成验证" });
  await w.goto(project);
  await act(w, "life_close", { check_note: "核对完成" });
  await s.goto(project);
  await expectText(s, "结项回执");
  assert.equal(await s.locator(".action-form").count(), 0);
  assert.equal((await s.request.get(file)).status(), 404);
  await s.goto("/?scope=done");
  await expectText(s, title);
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    await demo(browser);
    await demoDecisions(browser);
    await journey(browser);
    assert.deepEqual(errors, []);
    console.log("Portal UI, role separation, document checks and multi-user journey passed.");
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e.stack); process.exitCode = 1; });
