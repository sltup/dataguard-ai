import assert from "node:assert/strict";
import test from "node:test";
import {execFileSync} from "node:child_process";
import {existsSync} from "node:fs";
import {mathTree} from "../dataguard/workspace_assets/basel.mjs";

const plain=tree=>typeof tree==="string"?tree:tree.slice(1).map(plain).join("");
const tags=tree=>typeof tree==="string"?[]:[tree[0],...tree.slice(1).flatMap(tags)];
test("every reviewed expression and alternate reconstruction renders with safe native MathML",()=>{
  const python=existsSync(".venv/bin/python")?".venv/bin/python":"python";
  const data=JSON.parse(execFileSync(python,["-c",
    "import json;from dataguard import basel_math as m,basel_text_math as t;"+
    "print(json.dumps([[r['id'],x['tree']] for r in m.graphics()+t.shipped() for x in "+
    "(r['expressions']+([r['reconstruction']] if r.get('reconstruction') else []))]))"
  ],{encoding:"utf8",maxBuffer:10_000_000}));
  assert.ok(data.length>=901);
  const allowed=new Set("mi mo mn mrow msqrt mfrac msub msup mover munder munderover".split(" "));
  for(const [key,tree] of data){
    const markup=mathTree(tree);
    assert.ok(tags(markup).every(x=>allowed.has(x)),key);
    assert.ok(plain(markup).length>0,key);
  }
});
test("powers, sum endpoints and subtraction stay unambiguous in MathML",()=>{
  assert.equal(plain(mathTree(["-","A",["-","B","C"]])),"A−(B−C)");
  assert.equal(plain(mathTree(["*",["+","A","B"],"C"])),"(A+B)·C");
  assert.equal(plain(mathTree(["^",["neg","x"],"2"])),"(−x)2");
  assert.equal(plain(mathTree(["chain",["<=","0","D"],["<","D","1"]])),"0≤D<1");
  assert.ok(tags(mathTree(["sum_for","i","1","N",["index","A","i"]])).includes("munderover"));
  assert.ok(tags(mathTree(["/","R",["sqrt","K"]])).includes("msqrt"));
  assert.equal(plain(mathTree(["pct","7.0"])),"7.0%");
  assert.equal(plain(mathTree("Outflow_30d")),"Outflow30d");
  assert.throws(()=>mathTree("30d"));
  assert.equal(plain(mathTree(["exp",["neg","t"]])),"e−t");
  assert.match(plain(mathTree(["any_of",["<","x","0"],[">","x","1"]])),/∨/);
});
test("no foreign tags, URLs or custom markup in the formula renderer",()=>{
  for (const bad of [["script","x"],["annotation-xml","thing"],["style","svg"],"javascript:print()","<img>",null,{},[],["/","a"]]){
    assert.throws(()=>mathTree(bad));
  }
  let x="1";
  for(let i=0;i<200;i++)x=["neg",x];
  assert.throws(()=>mathTree(x));
});
