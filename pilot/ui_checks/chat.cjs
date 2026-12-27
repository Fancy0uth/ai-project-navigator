const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const baseURL=process.argv[2], captures=process.env.PILOT_SCREENSHOTS;
assert.match(baseURL,/^http:\/\/127.0.0.1:\d+$/);
const errors=[];
let active;
async function login(browser, role){
  const page=await browser.newPage({baseURL,locale:"zh-CN",viewport:{width:1440,height:940},reducedMotion:"reduce"});
  active=page;
  page.on("pageerror",e=>{console.log("pageerror",e.message);errors.push(e.message);});
  page.on("response",r=>{if(r.status()>=400)errors.push([r.status(),r.url()]);});
  page.on("dialog",d=>d.accept());
  page.setDefaultTimeout(7200);
  await page.goto("/demo/");
  await page.locator('button[value="demo.'+role+'"]').click();
  return page;
}
async function project(page,title){
  await page.goto("/");
  await page.locator(".roster-row").filter({hasText:title}).click();
  await page.locator(".suggestion").first().waitFor();
  assert.match(await page.locator(".chat-head").innerText(),/接口测试/);
}
async function ask(page,question,expected){
  const input=page.locator("[data-input]");
  const n=await page.locator(".chat-answer").count();
  await input.fill(question);
  await page.locator(".chat-send").click();
  await page.locator(".chat-answer:not(.is-writing)").nth(n).waitFor();
  assert.match(await page.locator(".chat-answer").nth(n).innerText(),expected);
  assert.ok(!await page.locator("[data-chat-error]").isVisible());
}
async function snap(page,name){
  if(captures)await page.screenshot({path:path.join(captures,"chat-"+name+".png")});
}
(async()=>{
 const browser=await chromium.launch({headless:true});
 try {
  const wen=await login(browser,"wenhui");
  await wen.locator(".home-head [data-open-chat]").click();
  await wen.locator(".suggestion").first().waitFor();
  await ask(wen,"列出待办",/核对材料/);
  await wen.locator("[data-close-chat]").click();
  await project(wen,"青苗实验室");
  await wen.setViewportSize({width:1366,height:768});
  await wen.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  await snap(wen,"laptop");
  assert.ok(await wen.locator(".chat-send").evaluate(n=>n.getBoundingClientRect().bottom <= innerHeight));
  await wen.setViewportSize({width:1440,height:940});
  await wen.locator("#work").evaluate(n=>n.scrollIntoView());
  await snap(wen,"welcome");
  // Opening chat from split evidence mode must restore a visible, focused rail.
  const task=wen.locator(".task").filter({has:wen.locator('[data-assistant][data-kind="support"]')}).first();
  await task.locator("[data-op=inspect]").click();
  await task.locator("[data-split]").click();
  assert.equal(await wen.locator("#dialogue").isVisible(),false);
  await task.locator("[data-discuss]").click();
  assert.ok(await wen.locator("#dialogue").isVisible(),"split mode still hides chat");
  assert.ok(await wen.locator("[data-input]").evaluate(n=>n===document.activeElement));
  await task.locator("[data-op=inspect]").click();
  await ask(wen,"教室设备怎么协调？",/需要跟进/);
  assert.match(await wen.locator(".reply-meta").first().innerText(),/资源协调/);
  const selector=wen.locator("[data-context]");
  const previous=await selector.inputValue();
  const input=wen.locator("[data-input]");
  await input.fill("尚未发送的草稿");
  await selector.selectOption({index:await selector.locator("option").count()-1});
  await wen.locator(".suggestion").first().waitFor();
  assert.equal(await input.inputValue(),"");
  await selector.selectOption(previous);
  await wen.locator(".chat-answer").waitFor();
  assert.equal(await input.inputValue(),"尚未发送的草稿");
  await ask(wen,"起草一段补件回复",/投影/);
  await ask(wen,"再短一点",/投影/);
  assert.equal(await wen.locator(".reply-meta").last().innerText().then(t=>t.includes("需求办理")),true);
  await snap(wen,"teacher");
  await wen.getByText("带入表单",{exact:true}).last().click();
  const form=wen.locator(".action-form").filter({has:wen.locator('[name=action][value=support_return]')});
  await form.locator("textarea[name=note]").waitFor();
  assert.match(await form.locator("textarea[name=note]").inputValue(),/投影/);
  assert.equal(await form.locator("[name=assistant_token]").count(),1);
  await form.locator("button[type=submit]").click();
  await wen.waitForLoadState();
  const student=await login(browser,"student");
  await project(student,"拾叶");
  await student.locator("#work").evaluate(n=>n.scrollIntoView());
  await ask(student,"上传文件有什么格式和大小要求？",/12 MB/);
  await student.locator(".chat-refs summary").click();
  await student.locator(".chat-ref").first().waitFor();
  await snap(student,"student");
  await student.reload();
  await student.locator(".chat-answer").first().waitFor();
  assert.match(await student.locator(".chat-answer").first().innerText(),/12 MB/);
  for(const width of [1366,1024,768,390,320]){
    await student.setViewportSize({width,height:820});
    if(width<944 && !await student.locator("#dialogue").isVisible()) await student.locator(".chat-launch").click();
    await student.locator(".chat-answer").first().waitFor();
    const overflow=await student.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
    assert.ok(overflow<=0,"student "+width+" overflow "+overflow);
    if(width===390)await snap(student,"phone");
  }
  await ask(student,"报销补贴最多能领几次？",/资料不足/);
  await student.getByText("转给小亚老师",{exact:true}).last().click();
  await student.locator(".handoff textarea").fill("咨询校内报销");
  await student.locator("[data-close-chat]").click();
  await student.locator(".chat-launch").click();
  await student.getByText("转给小亚老师",{exact:true}).last().click();
  assert.equal(await student.locator(".handoff textarea").inputValue(),"咨询校内报销");
  await student.locator(".handoff .chat-primary").click();
  await student.locator(".chat-sent").waitFor();
  await student.locator("[data-clear]").click();
  await student.locator(".suggestion").first().waitFor();
  assert.equal(await student.locator("[data-agent]").innerText(),"按阶段查资料");
  await student.locator("[data-close-chat]").click();
  const xiaoya=await login(browser,"xiaoya");
  await xiaoya.locator(".inquiry-item summary").first().click();
  assert.equal(await xiaoya.locator(".inquiry-item a").count(),0);
  await xiaoya.locator("[name=answer]").fill("请带好凭证，先来中心咨询。");
  await xiaoya.locator("#inquiries button[type=submit]").click();
  await student.goto("/");
  await student.locator(".inquiry-item summary").first().click();
  assert.match(await student.locator(".inquiry-answer").innerText(),/请带好凭证/);
  await project(xiaoya,"回环计划");
  await ask(xiaoya,"写一份评审提纲",/投影/);
  assert.equal(await xiaoya.getByText("带入表单",{exact:true}).count(),0);
  const mentor=await login(browser,"mentor");
  await project(mentor,"邻里问答");
  await ask(mentor,"对照月报总结本月进展",/先核对/);
  assert.match(await mentor.locator(".reply-meta").first().innerText(),/月报与成长/);
  await mentor.locator(".reply-tools").getByText("下月跟进",{exact:true}).click();
  const watch=mentor.locator(".task [data-question]").first();
  await watch.waitFor();
  await mentor.waitForFunction(()=>document.querySelector(".task [data-question]")?.value.includes("需要跟进"));
  await mentor.locator(".task [data-op=watch]").first().click();
  await mentor.locator(".task [data-watch-feedback]").filter({hasText:"已加入"}).first().waitFor();
  assert.deepEqual(errors,[]);
  console.log("Teacher/students, private threads, model HTTP, citations, manual draft transfer and human replies passed.");
 }catch(e){
   if(active){
     await snap(active,"error");
     console.error(errors,(await active.locator("#dialogue").innerText({timeout:1000}).catch(()=>"")).slice(-380));
   }
   throw e;
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
