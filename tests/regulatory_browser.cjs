// Optional headless acceptance. Local files, mock institutional endpoints, no application user data.
const assert=require("node:assert/strict");
const run=require("./workspace_browser.cjs");

run(async (page, prepare)=>{
  const panel=page.locator("#publication-panel");
  await panel.locator("summary").first().click();
  assert.ok(await page.locator("#publication-admin").isHidden());
  await page.evaluate(async()=>{
    const post=async(path,body,upload=false)=>{
      const headers=upload?{"Content-Type":"text/csv","X-DataGuard-Filename":"limits.csv"}:{"Content-Type":"application/json"};
      const response=await fetch("/api/"+path,{method:"POST",headers,body:upload?body:JSON.stringify(body)});
      if(!response.ok)throw Error(path+" "+response.status);
      return response.json();
    };
    const file=await post("excel","entity_id;date;scope;unit;Н6\nprivate-1;2027-01-31;universal;pct;26\n",true);
    await post("profile",{id:file.id,table:file.sheets[0].table,monitor:true,interval_seconds:3600});
  });
  await panel.getByText("Проверено частично",{exact:false}).first().waitFor();
  await panel.getByText("Источник недоступен").waitFor();
  await page.fill("#publication-query","Норматив");
  await page.click("#publication-search button");
  await page.locator("#publication-results article a").first().waitFor();
  assert.ok(await page.locator("#publication-admin").isHidden());
  await prepare("regulatory-admin");
  await page.locator("#publication-admin").waitFor();
  await page.selectOption("#publication-authority","cbr");
  const item=panel.locator(".publication-item").filter({hasText:"112-П"}).first();
  await item.locator(":scope > summary").click();
  const links=item.locator(".publication-impact");
  await links.locator("summary").click();
  assert.ok((await links.innerText()).includes("Совпадает код показателя"));
  const field=k=>item.locator('[name="'+k+'"]');
  assert.equal(await field("field").inputValue(),"Н6");
  assert.equal(await field("value").inputValue(),"25");
  const approve=item.getByRole("button",{name:"Утвердить для каталога"});
  assert.ok(await approve.isDisabled());
  await field("title").fill("Предел концентрации · демонстрация");
  await field("scope").fill("universal");
  await field("valid_from").fill("2027-01-01");
  await field("valid_to").fill("2028-01-01");
  await field("review").fill("Учебный пример. Для самостоятельного банка.");
  const verify=item.locator("input[type=checkbox]");
  const save=item.getByRole("button",{name:"Подготовить условие"});
  await save.click();
  await item.locator(".publication-preview strong").waitFor();
  await verify.check();
  assert.ok(await approve.isEnabled());
  await field("title").fill("Контроль концентрации · учебный пример");
  assert.ok(await approve.isDisabled());
  assert.ok(!await verify.isChecked());
  await save.click();
  await item.locator(".publication-preview strong").waitFor();
  await verify.check();
  for(const [width,height] of [[1360,940],[390,800]]){
    await page.setViewportSize({width,height});
    assert.ok(await panel.evaluate(n=>n.scrollWidth<=n.clientWidth+1),"wide panel "+width);
    await panel.screenshot({path:"var/internal-ui/approvals-"+width+".png"});
  }
  await approve.click();
  await panel.getByText(/Правило опубликовано в каталоге/).first().waitFor();
  await page.selectOption("#publication-filter","approved");
  await panel.getByText(/Н6 ≤ 25\s*%/).first().waitFor();
  assert.equal(await page.locator("#rule-list tr").count(),0);
  assert.ok(!(await panel.innerText()).includes("private-1"));
  await page.setViewportSize({width:1360,height:940});
  await page.reload();
  await page.locator("#publication-panel").waitFor();
  console.log("Automatic verification, archive search, admin revision checks and mobile layout passed");
},{archive:true}).catch(error=>{console.error(error);process.exitCode=1;});
