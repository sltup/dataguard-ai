import test from "node:test";
import assert from "node:assert/strict";
import { initialLayout, fitScene, zoomAt, fromScreen, toScreen, wire, nearestDock } from "../dataguard/workspace_assets/diagram.mjs";

test("dragging and zoom keep the field under the pointer independent of scale",()=>{
  const base={x:83,y:-70,k:.62},pos={x:133,y:271};
  const fixed=fromScreen(pos,base);
  for(const factor of [2,.01,1.4,100]){
    const next=zoomAt(base,factor,pos);
    assert.ok(next.k>=.18&&next.k<=2);
    const screen=toScreen(fixed,next);
    assert.ok(Math.abs(screen.x-pos.x)<1e-6&&Math.abs(screen.y-pos.y)<1e-6);
  }
});
test("automatic positions and fit leave room between up to eight cards on a laptop",()=>{
  for(let n=1;n<=8;n++){
    const dims=Array.from({length:n},(_,i)=>({w:236,h:168+(i%4)*44}));
    const boxes=initialLayout(dims);
    assert.equal(boxes.length,n);
    const camera=fitScene(boxes,940,470,20);
    for(const [i,b] of boxes.entries()){
      const a=toScreen(b,camera);
      const z=toScreen({x:b.x+b.w,y:b.y+b.h},camera);
      assert.ok(a.x>=19&&a.y>=19&&z.x<=921&&z.y<=451);
      for(const c of boxes.slice(i+1)){
        assert.ok(b.x+b.w+54<c.x||c.x+c.w+54<b.x||b.y+b.h+34<c.y||c.y+c.h+34<b.y);
      }
    }
  }
});
test("snap discovers the nearest card only in the magnet range, and never a forbidden cycle",()=>{
  const nodes=[{x:0,y:0,w:210,h:150},{x:500,y:0,w:210,h:150},{x:1000,y:0,w:210,h:150}];
  assert.equal(nearestDock(nodes,1,()=>true),null);
  nodes[1].x=232;
  assert.equal(nearestDock(nodes,1,()=>true),0);
  assert.equal(nearestDock(nodes,1,i=>i!==0),null);
  nodes[1].x=1050;
  assert.equal(nearestDock(nodes,1,()=>true),2);
});
test("an edge attaches to the near side in both directions with a selectable midpoint",()=>{
  for(const [a,b] of [[{x:45,y:40},{x:320,y:10}],[{x:320,y:10},{x:45,y:40}]]){
    const g=wire(a,b);
    assert.match(g.d,/^M/);
    assert.match(g.d,/C/);
    assert.equal(g.x,182.5);
    assert.equal(g.y,25);
    assert.doesNotMatch(g.d,/NaN|undefined/);
  }
});
