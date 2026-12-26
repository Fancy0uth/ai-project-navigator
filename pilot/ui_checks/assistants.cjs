const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");
const baseURL = process.argv[2];
assert.match(baseURL, /^http:\/\/127\.0\.0\.1:\d+$/);
const real = process.env.PILOT_TEST_MODEL === "1";
const errors = [];
const captures = process.env.PILOT_SCREENSHOTS;

async function login(browser, role) {
  const context = await browser.newContext({baseURL, locale:"zh-CN", reducedMotion:"reduce",
    viewport:{width:1340,height:920}});
  const page = await context.newPage();
  page.setDefaultTimeout(9000);
  page.on("pageerror",e=>errors.push(e.message));
  page.on("dialog",d=>d.accept());
  page.on("response",r=>{ if (r.status()>=500) errors.push(r.url()); });
  await page.goto("/demo/");
  await page.locator('button[value="demo.'+role+'"]').click();
  return page;
}
async function open(page, name) {
  await page.goto("/");
  await page.locator(".roster-row").filter({hasText:name}).click();
}
function form(page,key) {
  return page.locator(".action-form").filter({has: page.locator('[name=action][value='+key+']')});
}
async function submit(page, f) {
  const [res] = await Promise.all([page.waitForNavigation(),f.locator("button[type=submit]").click()]);
  assert.ok(res.ok(),res.status()+" on "+page.url());
}
async function run(page, el, op, status=200) {
  const [res] = await Promise.all([
    page.waitForResponse(r=>r.url().endsWith("/assistant/"),{timeout:97000}),
    el.locator("[data-op="+op+"]").click(),
  ]);
  const data = await res.json();
  assert.equal(res.status(),status,JSON.stringify(data).slice(0,200));
  return data;
}
async function inspect(page,kind,task) {
  const el=page.locator((task?".task ":"")+"[data-kind="+kind+"][data-assistant]");
  await run(page,el,"inspect");
  await el.locator("[data-quote] mark").waitFor();
  await el.locator("[data-check]").last().click();
  assert.ok(await el.locator("[data-quote] mark").innerText());
  if (real) {
    const start = Date.now();
    const result=await run(page,el,"generate");
    assert.equal(result.engine,"model",result.message);
    console.log(kind,Math.round((Date.now()-start)/100)/10,"s",result.checks[0].value);
    await el.locator(".as-model").waitFor();
  } else assert.equal(await el.locator("[data-op=generate]").isVisible(),false);
  for (const width of [320,390,768,1024,1366]) {
    await page.setViewportSize({width,height:900});
    const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
    assert.ok(overflow<=0, kind+" @"+width+" overflow "+overflow);
    if(width===390) {
      await el.locator("[data-jump-draft]").click();
      assert.ok(await el.locator("[data-draft]").evaluate(n=>document.activeElement===n));
    }
    if(width>=1024){
      const split=el.locator("[data-split]");
      await split.click();
      assert.equal(await split.getAttribute("aria-pressed"),"true");
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      if (captures && width===1366) await el.screenshot({path:path.join(captures,kind+"-wide.png")});
      await page.keyboard.press("Escape");
      assert.equal(await split.getAttribute("aria-pressed"),"false");
    }
    if(captures && (width===390||width===1366)) {
      await el.screenshot({path:path.join(captures,kind+"-"+width+".png")});
    }
  }
  return el;
}
(async()=>{
  const browser=await chromium.launch({headless:true});
  try{
    const [w,s,m,x]=await Promise.all(["wenhui","student","mentor","xiaoya"].map(r=>login(browser,r)));
    await open(w,"青苗实验室");
    await open(s,"青苗实验室");
    assert.equal(await s.locator("[data-assistant]").count(),0);
    const need=await inspect(w,"support",true);
    await need.locator("[data-mode=support_return]").click();
    assert.match(await need.locator("[data-draft]").inputValue(),/投影/);
    const second = await w.context().newPage();
    await second.goto(w.url());
    const stale=second.locator("[data-kind=support]");
    await run(second,stale,"inspect");
    await need.locator("[data-draft]").fill("请只确认投影设备。");
    await run(w,need,"apply");
    const ret=form(w,"support_return");
    await ret.locator("[data-detach]").waitFor();
    assert.equal(await ret.locator("textarea[name=note]").inputValue(),"请只确认投影设备。");
    assert.equal(await form(w,"support_reply").locator("textarea[name=note]").inputValue(),"");
    await submit(w,ret);
    await s.reload();
    const sup=form(s,"support_supplement");
    if(!await sup.isVisible())await sup.locator("..").locator("summary").click();
    await sup.locator("[name=note]").fill("自带投影仪，人数改为 24 人。");
    await submit(s,sup);
    await run(second,stale,"apply",409);
    await w.reload();
    const updated=await run(w,w.locator("[data-kind=support]"),"inspect");
    assert.ok(updated.checks.some(row=>row.value.includes("24")));
    await open(x,"回环计划");
    const pitch=await inspect(x,"pitch",true);
    assert.equal(await pitch.locator("[data-op=apply]").isVisible(),false);
    assert.ok((await pitch.locator("[data-draft]").inputValue()).length>10);
    assert.equal(await x.locator("[name=decision]").count(),0);
    await open(m,"邻里问答");
    const month=await inspect(m,"month",true);
    assert.match(await month.locator("[data-watches]").innerText(),/新用户/);
    await run(m,month,"apply");
    const review=form(m,"support_month_review");
    await review.locator("[data-detach]").waitFor();
    assert.equal(await review.locator("[name=outcome]").inputValue(),"");
    await month.locator("[data-question]").fill("仅导师关注社区搜索测试的完成率");
    await run(m,month,"watch");
    await month.locator("[data-watches] li").nth(1).waitFor();
    await run(m,month.locator("[data-watches] li").first(),"unwatch");
    await review.locator("[name=outcome]").selectOption("approve");
    await submit(m,review);
    await open(s,"邻里问答");
    assert.equal(await s.locator("[data-assistant]").count(),0);
    assert.ok(!(await s.content()).includes("仅导师关注"));
    assert.deepEqual(errors,[]);
    console.log("Four demo roles, evidence, stale form, student supplement, Pitch, private follow-up and approval passed.");
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
