const assert = require("node:assert/strict");
const run = require("./workspace_browser.cjs");

run(async (page, prepare) => {
  await prepare("archive-fixture");
  await page.evaluate(async () => {
    const post = async (path, body, file=false) => {
      const r = await fetch("/api/" + path, {method: "POST",
        headers: file ? {"Content-Type": "text/csv", "X-DataGuard-Filename": "rates.csv"}
                      : {"Content-Type": "application/json"},
        body: file ? body : JSON.stringify(body)});
      if (!r.ok) throw Error(path+" "+r.status);
      return r.json();
    };
    const mart = await post("excel", "date;amount\n2026-02-28;9\n", true);
    const ref = {id: mart.id, table: mart.sheets[0].table};
    await post("profile",ref);
    const {items} = await post("rules/candidates", {query: "резервирование"});
    const draft = await post("rules/preview", {...ref, day_column:"date", day:"2026-02-28",
      valid_from:"2026-01-01", text:"Значение «amount» >= 10", candidate:items[0].id});
    await post("rules/confirm", {token:draft.token, confirmed:true, interval_seconds:300,
      boundary_ok:draft.boundary_ok});
  });
  const list = page.locator("#rule-list");
  await list.locator('[data-status="breach"]').waitFor();
  await list.getByRole("button", {name:"Отмена по акту"}).click({timeout:2600});
  const modal = page.locator("#rule-repeal");
  const find = page.locator("#repeal-query");
  await find.fill("списание");
  await find.press("Enter");
  await page.locator("#repeal-notices").getByText(/<b>Тест<\/b>/).waitFor();
  assert.equal(await modal.locator("#repeal-notices b").count(),0);
  await find.fill("резервировании");
  await find.press("Enter");
  await modal.getByText("Признать утратившим", {exact:false}).first().click();
  assert.equal(await modal.locator("#repeal-notices b").count(),0);
  await page.fill("#repeal-date","2026-02-28");
  const preview = modal.getByRole("button", {name:"Показать последствия"});
  await preview.click();
  const confirm = page.locator("#repeal-confirm");
  await confirm.waitFor();
  assert.match(await modal.innerText(), /2026-02-28/);
  assert.match(await modal.innerText(), /Снять с контроля 1 инцидент\s/);
  assert.ok(await confirm.isDisabled());
  await page.check("#repeal-verified");
  assert.ok(await confirm.isEnabled());
  await page.fill("#repeal-date","2026-02-27");
  assert.ok(await confirm.isHidden());
  await page.fill("#repeal-date","2026-02-28");
  await preview.click();
  await confirm.waitFor();
  await page.check("#repeal-verified");
  const fit = async () => assert.ok(await modal.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
  await fit();
  await modal.screenshot({path:"var/internal-ui/rule-repeal.png"});
  await page.setViewportSize({width:390,height:780});
  await fit();
  await modal.screenshot({path:"var/internal-ui/rule-repeal-mobile.png"});
  await confirm.click();
  await modal.waitFor({state:"hidden"});
  await list.locator("tr").waitFor({state:"detached"});
  await page.setViewportSize({width:1360,height:940});
  await page.reload();
  await page.locator("#rule-archive > summary").click();
  await page.check("#rule-archived-only");
  const history = page.locator("#rule-history");
  await history.getByText(/Основание утратило силу/).first().waitFor();
  const text = await history.innerText();
  for (const phrase of ["Учебный акт № 1","Учебный акт № 2","2026-02-28","Нарушение"]) {
    assert.ok(text.includes(phrase),phrase);
  }
  assert.equal(await list.getByText("Возобновить").count(),0);
  const event = page.locator("#monitor-incidents-rows tr").filter({hasText:"Основание утратило силу"});
  await event.locator('a[href="#incident-details"]').click();
  await page.locator("#incident-detail-timeline li").nth(1).waitFor();
  assert.match(await page.locator("#incident-detail-status").innerText(),/Основание утратило силу/);
  assert.doesNotMatch(await page.locator("#incident-details").innerText(),/Устранён|Проверка восстановления/);
  assert.equal(await page.locator("#monitor-retired").innerText(),"1");
  assert.equal(await page.locator("#monitor-resolved").innerText(),"0");
  await page.locator("#rule-archive").screenshot({path:"var/internal-ui/rule-history.png"});
  console.log("Rule archive, notice review, mobile and incident timeline passed");
}).catch(e=>{console.error(e);process.exitCode=1;});
