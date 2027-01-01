// Optional headless end-to-end exercise. Start on an empty workspace, with no user profile or remote calls.
const { chromium }=require("playwright");
const { spawn }=require("node:child_process");
const { once }=require("node:events");
const { randomUUID }=require("node:crypto");
const { createInterface }=require("node:readline");
const assert=require("node:assert/strict");
const { mkdirSync }=require("node:fs");
const serverScript=`
import sys,threading,tempfile
from pathlib import Path
from dataguard.workspace import create_server
with tempfile.TemporaryDirectory() as root:
    server=create_server(0,Path(root)/"demo.sqlite3",archive_online=False)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        print(server.server_port,flush=True)
        for line in sys.stdin:
            if line.strip()=="revise-test-formula":
                # Private test process only. Do not edit the actual mapping or source files.
                from dataguard import internal_calculations as ic
                ic.OV1_FORMS["C 02.00.a"]=dict(ic.OV1_FORMS["C 02.00"])
                print("fixture-ready",flush=True)
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
`;
async function main(){
  const env=Object.fromEntries(["PATH","HOME","TMPDIR","LANG","LC_ALL","SYSTEMROOT"].filter(k=>process.env[k])
    .map(k=>[k,process.env[k]]));
  const child=spawn("python",["-c",serverScript],{env,stdio:["pipe","pipe","inherit"]});
  let browser;
  try {
    const lines=createInterface({input:child.stdout});
    const [port]=await Promise.race([once(lines,"line"),once(child,"exit").then(()=>{throw Error("Server failed to start");})]);
    assert.match(port,/^[0-9]{1,5}$/);
    const origin="http://127.0.0.1:"+port;
    browser=await chromium.launch({channel:"chrome",headless:true,env});
    const ctx=await browser.newContext({locale:"ru-RU",viewport:{width:1360,height:940},serviceWorkers:"block"});
    const external=[],errors=[],wide=[];
    await ctx.route("**/*",route=>{
      if (new URL(route.request().url()).origin===origin) return route.continue();
      external.push("blocked");
      return route.abort();
    });
    const page=await ctx.newPage();
    page.setDefaultTimeout(16000);
    page.on("pageerror",err=>errors.push(err.name));
    page.on("response",response=>{
      if(response.status()>=400) errors.push([response.status(),new URL(response.url()).pathname.split("/").slice(1,4)]);
    });
    await page.goto(origin+"/",{waitUntil:"domcontentloaded"});
    await page.fill("#auth input[name=username]","internal_demo");
    await page.fill("#auth input[name=password]",randomUUID());
    await page.click("#signup-button");
    const calc=page.locator("#internal-reports");
    const output=page.locator("#internal-result");
    const incidents=page.locator("#monitor-incidents-rows");
    await calc.waitFor();
    mkdirSync("var/internal-ui",{recursive:true});
    for (const [key,label,amount] of [
      ["margin","Распределение логистики","80,00"],
      ["treasury","Использована дата проводки","2 500,00"],
      ["credit","Сохранился горизонт","1 005,00"],
      ["ov1","Применена предыдущая схема","90 000 000,00"]
    ]){
      await page.click("#internal-"+key);
      await output.getByText(label,{exact:false}).first().waitFor();
      const report=await output.innerText();
      assert.ok(report.replace(/\s/g," ").includes(amount),key+" gap");
      if (key==="ov1") {
        assert.match(report,/2025-06-30/);
        assert.match(report,/Общий итог/);
        assert.match(report,/Прочие риски/);
        assert.match(report,/Сумма сходится/);
        assert.match(report.replace(/\s/g," "),/30 000 000,00/);
        const source=output.getByRole("link",{name:/RWA OV1/});
        assert.match(await source.getAttribute("href"),/^https:\/\/www\.eba\.europa\.eu\/assets\/TE2025\//);
        assert.match(await source.getAttribute("rel"),/noreferrer/);
        const revisions=output.getByText("Как изменился расчёт",{exact:true});
        await revisions.click();
        await output.getByText("0630 + 0690 − 0755 − 0770",{exact:true}).waitFor();
        await output.getByText("C 02.00.a · выбрано",{exact:false}).first().waitFor();
        await revisions.click();
      }
      const capture=async (name,quality)=>{
        // Capture the example panel alone. Fixed chat controls are outside it.
        const launcher=page.locator("#agent-launcher");
        const hidden=await launcher.evaluate(n=>n.hidden);
        await launcher.evaluate(n=>{n.hidden=true;});
        try {
          await calc.screenshot({path:"var/internal-ui/"+name+".jpg",quality});
        } finally {
          await launcher.evaluate((n,value)=>{n.hidden=value;},hidden);
        }
      };
      await capture(key,90);
      await page.setViewportSize({width:375,height:812});
      assert.ok(await calc.evaluate(n=>n.scrollWidth<=n.clientWidth+1&&n.getBoundingClientRect().right<=innerWidth+1),key+" mobile width");
      if (await output.locator(".table-wrap:visible").evaluateAll(nodes=>nodes.some(n=>n.scrollWidth>n.clientWidth+1)))
        wide.push(key);
      await capture(key+"-mobile",85);
      await page.setViewportSize({width:1360,height:940});
      await page.click("#internal-partial");
      await output.getByText("Данных недостаточно",{exact:true}).waitFor();
      await page.click("#internal-normal");
      await output.getByText("Расчёт подтверждён",{exact:true}).waitFor();
      const pending=page.waitForEvent("download");
      await page.click("#internal-download");
      const file=await pending;
      assert.equal(file.suggestedFilename(),"dataguard-"+key+"-normal.xlsx");
      await page.click("#internal-fault");
      await output.getByText(label,{exact:false}).first().waitFor();
      await page.click("#internal-load");
      await page.locator("#internal-consent").waitFor();
      await page.fill("#internal-interval","60");
      await page.click("#internal-confirm");
      await page.locator("#internal-tracking").waitFor();
      await incidents.locator("tr",{hasText:"dataguard-"+key+"-fault.xlsx"}).filter({hasText:"Открыт"}).first().waitFor();
      await page.locator("#dismiss-incident").click({timeout:2000}).catch(()=>{});
      await page.locator("#internal-tracking a[href='#file-versions']").click();
      await page.setInputFiles("#replace-file input",{name:file.suggestedFilename(),
        mimeType:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        buffer:require("node:fs").readFileSync(await file.path())});
      await page.click("#replace-file button");
      await page.locator("#file-preview").getByText("Прогноз после замены",{exact:true}).waitFor();
      await page.locator("#file-preview").getByText("Расхождений после пересчёта — 0",{exact:false}).waitFor();
      await page.click("#file-preview button[value=replace]");
      await page.waitForFunction(filename=>document.querySelector("#version-history li")?.textContent.includes(filename),
        file.suggestedFilename());
      // The source label remains stable even when a new filename is recorded in its version history.
      await incidents.locator("tr",{hasText:"dataguard-"+key+"-fault.xlsx"}).filter({hasText:"Устранён"}).first().waitFor();
      await page.locator("#dismiss-incident").click({timeout:2000}).catch(()=>{});
      console.log(key,"loaded, opened, replaced and resolved");
    }
    assert.equal(await incidents.locator("tr").count(),8);
    await page.click("#report-map > summary");
    const map=page.locator("#report-map");
    await page.click("#map-demo");
    await map.getByText("Расхождения взаимно погашаются",{exact:false}).first().waitFor();
    assert.match(await map.innerText(),/120/);
    assert.equal(await page.locator("#map-sheets input[type=checkbox]:checked").count(),3);
    assert.doesNotMatch(await map.textContent(),/demo-001/);
    await page.click("#map-show");
    await map.getByText("demo-001",{exact:false}).first().waitFor();
    const body=await map.innerText();
    assert.match(body,/40/);
    assert.match(body,/Комиссия/);
    assert.match(body,/Объём/);
    assert.match(body,/Скидка/);
    await page.locator("#agent-launcher").evaluate(n=>{n.hidden=true;});
    await page.locator("#map-row").screenshot({path:"var/internal-ui/report-map.jpg",quality:92});
    await page.setViewportSize({width:375,height:812});
    assert.ok(await map.evaluate(n=>n.scrollWidth<=n.clientWidth+1&&n.getBoundingClientRect().right<=innerWidth+1),"map mobile width");
    await page.click("#map-next");
    await map.getByText("demo-002",{exact:false}).first().waitFor();
    await page.click("#map-hide");
    assert.doesNotMatch(await map.textContent(),/demo-00[12]/);
    await page.fill("#map-find","2110");
    assert.match(await page.locator("#map-metrics").textContent(),/Выручка/);
    assert.match(await page.locator("#map-metrics").textContent(),/расхождений 1/);
    await page.selectOption("#map-standard","ifrs_ru");
    assert.equal(await page.locator("#map-insights").textContent(),"");
    assert.equal(await incidents.locator("tr").count(),8);
    await page.setViewportSize({width:1360,height:940});
    console.log("summary, evidence, pagination and regime isolation checked");
    await page.reload();
    await page.locator("#rule-archive > summary").click();
    const stored=page.locator("#rule-history .edition").filter({hasText:"EBA TE2025"}).first();
    await stored.locator("summary").click();
    await stored.getByText("0520 + 0755 + 0770",{exact:false}).first().waitFor();
    const citation=stored.locator("a");
    assert.match(await citation.getAttribute("href"),/^https:\/\/www\.eba\.europa\.eu\/assets\/TE2025\//);
    assert.equal(await citation.getAttribute("rel"),"noopener noreferrer");
    assert.doesNotMatch(await stored.innerText(),/OV-01|90000000|close-1/);
    await stored.screenshot({path:"var/internal-ui/rule-ov1.jpg",quality:94});
    await page.setViewportSize({width:375,height:812});
    assert.ok(await stored.evaluate(row=>row.scrollWidth<=row.clientWidth+1));
    console.log("stored method visible without private amounts");
    const revised=once(lines,"line");
    child.stdin.write("revise-test-formula\n");
    assert.equal((await revised)[0],"fixture-ready");
    await page.click("#internal-ov1");
    const book=page.locator("#internal-source option").filter({hasText:"dataguard-ov1-fault.xlsx"});
    await page.selectOption("#internal-source",await book.getAttribute("value"));
    await page.fill("#internal-day","2025-06-30");
    await page.click("#internal-preview");
    const comparison=output.locator("details").filter({hasText:"Предыдущая редакция"}).first();
    await comparison.waitFor();
    assert.match(await comparison.innerText(),/0520 \+ 0755 \+ 0770/);
    assert.match(await comparison.innerText(),/Открытых инцидентов нет/);
    assert.ok(await comparison.evaluate(row=>row.scrollWidth<=row.clientWidth+1));
    assert.ok(await page.locator("#internal-interval").isDisabled());
    assert.equal(await page.inputValue("#internal-interval"),"60");
    assert.equal(await page.locator("#internal-confirm").innerText(),"Утвердить замену и пересчитать");
    await page.click("#internal-confirm");
    await page.locator("#internal-tracking").waitFor();
    await page.locator("#rule-list tr").filter({hasText:"dataguard-ov1-fault.xlsx"})
      .filter({hasText:"Расхождение в расчёте"}).waitFor();
    await page.check("#rule-archived-only");
    const old=page.locator("#rule-history .edition").filter({hasText:"EBA TE2025"}).first();
    await old.getByText(/Заменена редакцией/).first().waitFor();
    await old.locator("summary").click();
    assert.match(await old.innerText(),/0520 \+ 0755 \+ 0770/);
    console.log("revised formula confirmed once, prior result and expression still available");
    assert.deepEqual(errors,[],"no errors before logout");
    await page.click("#logout");
    await page.locator("#signed-out").waitFor();
    assert.equal(await output.textContent(),"");
    assert.equal(await page.locator("#rule-history").textContent(),"");
    assert.deepEqual(external,[]);
    assert.deepEqual(errors,[]);
    assert.deepEqual(wide,[],"calculation tables need horizontal scrolling on a phone: "+wide.join(", "));
  } finally {
    await browser?.close();
    child.stdin.end();
    if (child.exitCode===null) await once(child,"exit");
  }
}
main().catch(error=>{console.error(error.message.slice(0,530));process.exitCode=1;});
