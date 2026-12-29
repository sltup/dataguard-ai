// Shared pan/zoom math. Only scene coordinates and SVG path data, never HTML from source names.
export const toScreen=({x,y},c)=>({x:c.x+c.k*x,y:c.y+c.k*y});
export const fromScreen=({x,y},c)=>({x:(x-c.x)/c.k,y:(y-c.y)/c.k});
export function zoomAt(c,factor,point) {
  const k=Math.max(.18,Math.min(2,c.k*factor)),at=fromScreen(point,c);
  return {x:point.x-k*at.x,y:point.y-k*at.y,k};
}

export function fitScene(boxes,width,height,pad=24) {
  if (!boxes.length||!width||!height) return {x:0,y:0,k:1};
  const x=Math.min(...boxes.map(b=>b.x)), y=Math.min(...boxes.map(b=>b.y));
  const w=Math.max(...boxes.map(b=>b.x+b.w))-x, h=Math.max(...boxes.map(b=>b.y+b.h))-y;
  const k=Math.max(.18,Math.min(1.12,(width-2*pad)/w,(height-2*pad)/h));
  return {x:(width-w*k)/2-x*k,y:(height-h*k)/2-y*k,k};
}

export function initialLayout(dims) {
  const width=Math.max(...dims.map(b=>b.w))+108;
  const height=Math.max(...dims.map(b=>b.h))+90;
  return dims.map((b,i)=>{
    const col=dims.length===2?i:[1,2,0][i%3];
    return {...b,x:col*width,y:Math.floor(i/3)*height+[0,37,-37][i%3]};
  });
}

export function nearestDock(boxes,i,allowed) {
  const b=boxes[i];
  let nearest=null,best=Infinity;
  for (const [j,a] of boxes.entries()) {
    if (i===j||!allowed(j)) continue;
    const dx=Math.abs((a.x+a.w/2)-(b.x+b.w/2)),dy=Math.abs((a.y+a.h/2)-(b.y+b.h/2));
    const gap=Math.hypot(Math.max(0,dx-(a.w+b.w)/2),Math.max(0,dy-(a.h+b.h)/2));
    const score=gap+Math.hypot(dx,dy)*.1;
    if (gap<46&&score<best) {best=score;nearest=j;}
  }
  return nearest;
}

export function wire(a,b) {
  const middle=(a.x+b.x)/2;
  const handle=Math.max(26,.49*Math.abs(b.x-a.x))*Math.sign(b.x-a.x||1);
  return {d:`M ${a.x} ${a.y} C ${a.x+handle} ${a.y}, ${b.x-handle} ${b.y}, ${b.x} ${b.y}`,
    x:middle,y:(a.y+b.y)/2};
}

export function svgNode(name,attrs={}) {
  const node=document.createElementNS("http://www.w3.org/2000/svg",name);
  for (const [key,value] of Object.entries(attrs)) node.setAttribute(key,String(value));
  return node;
}

export function make(tag,cls,value) {
  const el=document.createElement(tag);
  if (cls) el.className=cls;
  if (value!==undefined) el.textContent=value;
  return el;
}
export function button(text,cls,action,title) {
  const el=make("button",cls,text);
  el.type="button";
  if (action) el.onclick=action;
  if (title) {el.title=title;el.setAttribute("aria-label",title);}
  return el;
}
export function icon(name) {
  const el=svgNode("svg",{class:"dg-icon","aria-hidden":"true"});
  el.append(svgNode("use",{href:"#dg-"+name}));
  return el;
}

// One pointer capture per gesture. Moving a card and clicking it must not trigger both actions.
export function gesture(event,{start,move,end,stop}) {
  if (event.button!==0||!event.isPrimary) return;
  const el=event.currentTarget,pointer=event.pointerId;
  let dragging=false,done=false;
  const onmove=e=>{
    if (e.pointerId!==pointer) return;
    const dx=e.clientX-event.clientX,dy=e.clientY-event.clientY;
    if (!dragging&&Math.hypot(dx,dy)<5) return;
    if (!dragging) {
      dragging=true;
      el.setPointerCapture(pointer);
      start?.(e);
    }
    move?.(dx,dy,e);
  };
  const finish=e=>{
    if (done||e.pointerId!==pointer) return;
    done=true;
    window.removeEventListener("pointermove",onmove);
    window.removeEventListener("pointerup",finish);
    window.removeEventListener("pointercancel",finish);
    el.removeEventListener("lostpointercapture",finish);
    if (!dragging) return;
    const prevent=click=>{click.stopImmediatePropagation();click.preventDefault();};
    window.addEventListener("click",prevent,true);
    setTimeout(()=>window.removeEventListener("click",prevent,true),0);
    if (e.type==="pointerup") end?.(e);
    else stop?.(e);
  };
  window.addEventListener("pointermove",onmove);
  window.addEventListener("pointerup",finish);
  window.addEventListener("pointercancel",finish);
  el.addEventListener("lostpointercapture",finish);
}

export function createScene(screen,scene,tools,getBoxes) {
  let camera={x:0,y:0,k:1};
  const center=()=>({x:screen.clientWidth/2,y:screen.clientHeight/2});
  const relative=e=>{
    const rect=screen.getBoundingClientRect();
    return {x:e.clientX-rect.left,y:e.clientY-rect.top};
  };
  const label=button("100%","dg-scale",()=>fit(),"Вписать граф в окно");
  function paint(c) {
    camera=c;
    scene.style.transform=`translate(${c.x}px,${c.y}px) scale(${c.k})`;
    label.textContent=Math.round(100*c.k)+"%";
  }
  function fit() {
    if (screen.clientWidth) paint(fitScene(getBoxes(),screen.clientWidth,screen.clientHeight,24));
  }
  function zoom(k,p=center()) {paint(zoomAt(camera,k,p));}
  tools.replaceChildren(button("−","dg-less",()=>zoom(1/1.2),"Отдалить"),label,
    button("+","dg-more",()=>zoom(1.2),"Приблизить"));
  screen.onwheel=e=>{
    if (e.target.closest(".dg-scroll")) return;
    e.preventDefault();
    zoom(Math.exp(-Math.max(-120,Math.min(120,e.deltaY))*.002),relative(e));
  };
  screen.onpointerdown=e=>{
    if (e.target.closest(".dg-node,button,input,select,a")) return;
    const c=camera;
    gesture(e,{move:(dx,dy)=>paint({...c,x:c.x+dx,y:c.y+dy})});
  };
  screen.onkeydown=e=>{
    if (e.target!==screen) return;
    const dx={ArrowLeft:40,ArrowRight:-40}[e.key]||0,dy={ArrowUp:40,ArrowDown:-40}[e.key]||0;
    if (dx||dy) {paint({...camera,x:camera.x+dx,y:camera.y+dy});e.preventDefault();}
    if (e.key==="+"||e.key==="=") zoom(1.2);
    if (e.key==="-") zoom(1/1.2);
    if (e.key==="0") fit();
  };
  new ResizeObserver(fit).observe(screen);
  return {fit,get scale(){return camera.k;},point:e=>fromScreen(relative(e),camera),
    focus(box){
      const k=Math.max(.68,Math.min(1.12,(screen.clientWidth-48)/box.w,(screen.clientHeight-32)/box.h));
      paint({x:center().x-(box.x+box.w/2)*k,y:center().y-(box.y+box.h/2)*k,k});
    }};
}
