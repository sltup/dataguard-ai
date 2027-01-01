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
    options={"archive_online":False}
    if "with-archive" in sys.argv:
        import httpx
        sys.path.insert(0,"tests")
        from test_regulatory_updates import Feed,convert
        from dataguard import publications, regulatory_archive, regulatory_approval
        regulatory_archive.BATCH["basel"]=1
        publications.convert_public=convert
        options={"archive_online":True,"archive_transport":httpx.MockTransport(Feed())}
    server=create_server(0,Path(root)/"demo.sqlite3",**options)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        print(server.server_port,flush=True)
        for line in sys.stdin:
            if line.strip()=="regulatory-admin":
                regulatory_approval.role(server.state.path,"grant",1)
                print("ok",flush=True)
            if line.strip()=="catalog-fixture":
                sys.path.insert(0,"tests")
                from test_catalog_archive import versions
                from dataguard import catalog_archive
                with server.state.transaction() as db:
                    db.execute("BEGIN IMMEDIATE")
                    for graph in versions()[1:]:
                        catalog_archive.record(db,graph)
                    catalog_archive.record(db,versions()[0])
                print("ok",flush=True)
            if line.strip()=="archive-fixture":
                from dataguard import regulatory_corpus as corpus
                from dataguard.source_markdown import markdown
                corpus.ROOT=Path(root)/"knowledge"
                corpus.build(corpus.ROOT,[
                    ("cbr","Учебный акт № 1","a"*64,markdown("a"*64,[
                        "Резервирование должно соответствовать условиям демонстрационной проверки."])),
                    ("cbr","Учебный акт № 2","b"*64,markdown("b"*64,[
                        "Признать утратившим силу пункт о резервировании с 28 февраля 2026 года.",
                        "Пункт 7 о списании признать утратившим силу. <b>Тест</b>"]))
                ])
                print("ok",flush=True)
            if line.strip() in ("grant","grant-case","revoke"):
                if line.strip()=="grant-case":
                    from dataguard.support import ticket
                    p=server.state.import_excel(1,"private.csv",b"key,amount\\n1,2\\n")
                    with server.state.transaction() as db:
                        ticket(db,p["id"],["older"],dict(kind="rows",day="2025-11-30",
                            conditions=[">= 50","<= 10"],
                            valid_from="2025-01-01",valid_to="2026-01-01",reason="incompatible_bounds",
                            rules=[4,5]))
                        ticket(db,p["id"],["support-demo"],dict(kind="combined",day="2025-12-31",
                            conditions=["X1 >= порог скрыт","X2 >= порог скрыт","X1 + X2 <= порог скрыт"],
                            valid_from="2025-01-01",valid_to="2026-01-01",reason="joint_conflict",
                            rules=[1,2,3],unknown="private-test"))
                with server.state.transaction() as db:
                    if line.strip().startswith("grant"):
                        db.execute("INSERT OR IGNORE INTO support_staff SELECT id FROM users WHERE username='internal_demo'")
                    else:
                        db.execute("DELETE FROM support_staff")
                print("ok",flush=True)
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
`;
module.exports=async function run(check, options={}){
  const env=Object.fromEntries(["PATH","HOME","TMPDIR","LANG","LC_ALL","SYSTEMROOT"].filter(k=>process.env[k])
    .map(k=>[k,process.env[k]]));
  const child=spawn("python",["-c",serverScript,...(options.archive?["with-archive"]:[])],{env,stdio:["pipe","pipe","inherit"]});
  let browser;
  try {
    const lines=createInterface({input:child.stdout});
    const [port]=await Promise.race([once(lines,"line"),once(child,"exit").then(()=>{throw Error("Server failed to start");})]);
    assert.match(port,/^[0-9]{1,5}$/);
    const origin="http://127.0.0.1:"+port;
    browser=await chromium.launch({channel:"chrome",headless:true,env});
    const ctx=await browser.newContext({locale:"ru-RU",viewport:{width:1360,height:940},serviceWorkers:"block"});
    const external=[],errors=[];
    await ctx.route("**/*",route=>{
      if (new URL(route.request().url()).origin===origin) return route.continue();
      external.push("blocked");
      return route.abort();
    });
    const page=await ctx.newPage();
    page.setDefaultTimeout(16000);
    page.on("pageerror",err=>errors.push(err.name));
    page.on("response",response=>{if(response.status()>=400) errors.push(response.status());});
    page.on("console",msg=>{if(msg.type()==="error") errors.push(msg.text().slice(0,75));});
    await page.goto(origin+"/",{waitUntil:"domcontentloaded"});
    await page.fill("#auth input[name=username]","internal_demo");
    await page.fill("#auth input[name=password]",randomUUID());
    await page.click("#signup-button");
    await page.locator("#signed-in").waitFor();
    mkdirSync("var/internal-ui",{recursive:true});
    const role=async name=>{
      const done=once(lines,"line");
      child.stdin.write(name+"\n");
      await done;
    };
    await check(page,role);
    assert.deepEqual(external,[]);
    assert.deepEqual(errors,[]);
  } finally {
    await browser?.close();
    child.stdin.end();
    if (child.exitCode===null) await once(child,"exit");
  }
};
