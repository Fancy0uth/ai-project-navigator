const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

const [baseURL, op] = process.argv.slice(2);
assert.match(baseURL, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.ok(["publish", "withdraw"].includes(op));
const errors = [];
const captures = process.env.PILOT_SCREENSHOTS;

async function login(browser, username) {
  const page = await browser.newPage({
    baseURL, locale: "zh-CN", reducedMotion: "reduce", viewport: { width: 1340, height: 920 },
  });
  page.setDefaultTimeout(9000);
  page.on("pageerror", e => errors.push(e.message));
  page.on("dialog", d => d.accept());
  page.on("response", r => { if (r.status() >= 500) errors.push(r.url()); });
  if (username.startsWith("demo.")) {
    await page.goto("/demo/");
    await page.locator('button[value="'+username+'"]').click();
  } else {
    await page.goto("/login/");
    await page.fill("#id_username", username);
    await page.fill("#id_password", process.env.KB_TEST_PASSWORD);
    await page.getByRole("button", { name: "登录工作台" }).click();
  }
  await page.waitForURL(baseURL + "/");
  return page;
}

async function layout(page, name) {
  for (const width of [320, 390, 768, 1024, 1366]) {
    await page.setViewportSize({ width, height: 900 });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    assert.ok(overflow <= 0, name+" @"+width+" overflow "+overflow);
    if (captures && [390, 1366].includes(width)) {
      await page.screenshot({ path: path.join(captures, "knowledge-"+name+"-"+width+".png"), fullPage:true });
    }
  }
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await login(browser, "kb.wenhui");
    await page.locator('.topnav a[href="/knowledge/"]').click();
    await page.locator("#editor").waitFor();
    if (op === "publish") {
      await layout(page, "editor");
      await page.fill("#id_title", "场地预约指南");
      await page.selectOption("#id_stage", "draft");
      await page.setInputFiles("#id_file", {
        name: "场地安排与使用说明.md",
        mimeType: "text/markdown",
        buffer: Buffer.from("场地预约截止时间为周四下午三点。请提前核对教室和人数。"),
      });
      await page.getByRole("button", {name:"保存并预览"}).click();
      assert.match(await page.locator("#preview").innerText(), /周四下午三点/);
      assert.match(await page.locator("#preview .badge").innerText(), /待发布/);
      await layout(page, "preview");
      await page.locator('input[name="confirm"]').check();
      await page.getByRole("button", {name:"发布给学生"}).click();
      await page.getByRole("button", {name:"撤下资料"}).waitFor();
      assert.match(await page.locator("#preview .badge").innerText(), /已发布/);
      await layout(page, "published");
      for (const username of ["kb.student", "demo.student", "demo.wenhui"]) {
        const outsider = await login(browser, username);
        assert.equal(await outsider.locator('a[href="/knowledge/"]').count(), 0);
        const response = await outsider.goto(page.url());
        assert.equal(response.status(), 403, username);
        assert.ok(!(await outsider.content()).includes("周四下午三点"));
        await outsider.close();
      }
    } else {
      await page.fill("#kb-search", "场地预约");
      await page.getByRole("button", {name:"搜索资料"}).click();
      await page.locator(".kb-editions a").filter({hasText:"场地预约指南"}).click();
      await page.getByRole("button", {name:"撤下资料"}).click();
      await page.getByText("已撤下", {exact:true}).first().waitFor();
      assert.equal(await page.getByRole("button", {name:"撤下资料"}).count(), 0);
      await layout(page, "withdrawn");
    }
    const student = await login(browser, "kb.student");
    await student.locator(".roster-row").filter({hasText:"资料验证草稿"}).click();
    await student.locator(".suggestion").first().waitFor();
    await student.locator("[data-input]").fill("场地预约截止时间是什么？");
    await student.locator(".chat-send").click();
    const answer = await student.locator(".chat-answer:not(.is-writing)").innerText();
    if (op === "publish") {
      assert.match(answer, /周四下午三点/);
      await student.locator(".chat-refs summary").click();
      assert.match(await student.locator(".chat-ref").first().innerText(), /场地预约指南.*第 1 版/);
      await student.locator("#work").evaluate(el=>el.scrollIntoView());
      if (captures) await student.screenshot({path:path.join(captures,"knowledge-dialog.png")});
    } else {
      assert.match(answer, /资料不足/);
      assert.ok(!(await student.locator("#dialogue").innerText()).includes("周四下午三点"));
    }
    assert.deepEqual(errors, []);
    console.log("Knowledge browser passed:", op);
  } finally {
    await browser.close();
  }
})().catch(error => {console.error(error);process.exitCode = 1;});
