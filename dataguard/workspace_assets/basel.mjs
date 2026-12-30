// Data-only rendering. No HTML, TeX commands, remote fonts or dynamic expressions.
const greek={alpha:"α",beta:"β",gamma:"γ",delta:"δ",epsilon:"ε",theta:"θ",lambda:"λ",mu:"μ",nu:"ν",pi:"π",
  rho:"ρ",sigma:"σ",tau:"τ",psi:"ψ",phi:"φ",omega:"ω",zeta:"ζ",xi:"ξ",kappa:"κ",eta:"η",chi:"χ",
  Delta:"Δ",Gamma:"Γ",Phi:"Φ",Sigma:"Σ",Theta:"Θ",Omega:"Ω",infty:"∞"};
const operators={"*":"·","+":"+","-":"−","=":"=","<":"<",">":">","<=":"≤",">=":"≥","!=":"≠",in:"∈"};
const unary={neg:"−",plus:"+",pm:"±"};
const names=new Set("ln log floor ceil N G Phi phi sign negpart pos transpose max min corr cov var sd indicator case E P f norm delta avg median quantile vec psi".split(" "));
const row=(...terms)=>["mrow",...terms],op=x=>["mo",x];
const parens=x=>row(op("("),x,op(")"));
const join=(xs,sep=",")=>row(...xs.flatMap((v,i)=>i?[op(sep),v]:[v]));
function atom(s){
  if(/^\d+(?:\.\d+)?$/.test(s)) return ["mn",s];
  if(!/^[a-zA-Z][a-zA-Z0-9]*(?:_[a-zA-Z0-9]+)*$/.test(s)||s.length>1500) throw Error("Identifier");
  const [head,...rest]=s.split("_");
  if(rest.length) return ["msub",atom(head),join(rest.map(part=>
    /^\d+[a-zA-Z][a-zA-Z0-9]*$/.test(part)?["mi",part]:atom(part)))];
  return ["mi",Object.hasOwn(greek,s)?greek[s]:s];
}
export function mathTree(t,order=0,depth=0){
  if(depth>72) throw Error("Depth");
  if(typeof t==="string") return atom(t);
  if(!Array.isArray(t)||typeof t[0]!=="string"||t.length<2||t.length>501) throw Error("Shape");
  const [k,...a]=t;
  const read=(x,prec=0)=>mathTree(x,prec,depth+1);
  const arg=(i,p)=>read(a[i],p);
  const at=(p,x)=>p<order?parens(x):x;
  if(Object.hasOwn(operators,k)){
    const p=k==="*"?2:k==="+"||k==="-"?1:0;
    return at(p,row(arg(0,p),op(operators[k]),arg(1,p+(k==="-"?1:0))));
  }
  if(Object.hasOwn(unary,k)) return at(3,row(op(unary[k]),arg(0,k==="pm"?2:4)));
  if(k==="chain"){
    const parts=[read(a[0][1])];
    for(const [name,,v] of a){
      if(!Object.hasOwn(operators,name)) throw Error("Comparator");
      parts.push(op(operators[name]),read(v));
    }
    return row(...parts);
  }
  if(k==="index") return ["msub",arg(0),join(a.slice(1).map(x=>read(x)))];
  if(k==="/") return ["mfrac",arg(0),arg(1)];
  if(k==="^") return at(4,["msup",arg(0,5),arg(1)]);
  if(k==="sqrt") return ["msqrt",arg(0)];
  if(k==="exp") return ["msup",["mi","e"],arg(0)];
  if(k==="abs") return row(op("|"),arg(0),op("|"));
  if(k==="pct") return row(arg(0,4),op("%"));
  if(k==="mean") return ["mover",arg(0),op("¯")];
  if(k==="diff") return ["mfrac",row(op("∂"),arg(0)),row(op("∂"),arg(1))];
  if(k==="approx") return row(arg(0),op("≈"),arg(1));
  if(k==="any_of"||k==="all_of") return parens(join(a.map(v=>read(v)),k==="all_of"?"∧":"∨"));
  if(k==="V") return row(["msub",atom("V"),arg(0)],parens(join(a.slice(1).map(x=>read(x)))));
  if(k==="round_to") return row(["msub",atom("round"),arg(1)],parens(arg(0)));
  if(["sum_for","prod_for","max_for","integral"].includes(k)){
    const symbol={sum_for:"∑",prod_for:"∏",max_for:"max",integral:"∫"}[k];
    const integral=k==="integral";
    const low=integral?arg(1):row(arg(0),op("="),arg(1));
    return row(["munderover",op(symbol),low,arg(2)],arg(3,2),...(integral?[atom("d"),arg(0)]:[]));
  }
  if(["sum_all","sum_if","sum_over"].includes(k)){
    const low=k==="sum_all"?arg(0):row(arg(0),op(k==="sum_over"?"∈":":"),arg(1));
    return row(["munder",op("∑"),low],arg(a.length-1,2));
  }
  if(names.has(k))return row(atom(k),parens(join(a.map(x=>read(x)))));
  throw Error("Unknown math node");
}

function equation(expr){
  const node=([tag,...children])=>{
    const el=document.createElementNS("http://www.w3.org/1998/Math/MathML",tag);
    for(const child of children) el.append(typeof child==="string"?child:node(child));
    if(tag==="mover"){
      // Some system math fonts render only a very short macron over a wide expression.
      el.classList.add("bf-mean");
      el.setAttribute("accent","true");
    }
    return el;
  };
  const display=node(["math",mathTree(expr.tree)]);
  display.setAttribute("display","block");
  display.setAttribute("aria-label",expr.text);
  return display;
}

const kinds={formula:"Формула",symbol:"Обозначение",fragment:"Часть выражения",definition:"Определение",
  illustration:"Учебный пример",diagram:"Схема",condition:"Условие"};
const chapters={SCO:"Область применения",CAP:"Состав капитала",RBC:"Достаточность капитала",
  CRE:"Кредитный риск",MAR:"Рыночный риск",OPE:"Операционный риск",LEV:"Леверидж",
  LCR:"Покрытие ликвидности",NSF:"Стабильное фондирование",LEX:"Концентрация риска",
  MGN:"Маржинальное обеспечение",SRP:"Надзорная оценка",DIS:"Раскрытие информации",BCP:"Принципы надзора"};
const by=id=>document.getElementById("basel-"+id);
function box(tag,cls="",value){
  const node=document.createElement(tag);
  if(cls)node.className=cls;
  if(value!==undefined)node.textContent=String(value);
  return node;
}
function btn(label,action,cls=""){
  const b=box("button",cls,label);b.type="button";b.addEventListener("click",action);return b;
}
function anchor(title,href){
  const a=box("a","bf-source",title);a.href=href;a.target="_blank";a.rel="noopener noreferrer";return a;
}
function tile(label,text){
  const b=box("div","bf-tile");b.append(box("span","",label),box("b","",text));return b;
}
function equationCard(x){
  const wrap=box("div","bf-math");
  const viewport=box("div","bf-math-scroll");
  viewport.tabIndex=0;
  try {viewport.append(equation(x));} catch {viewport.append(box("code","",x.text));}
  const hint=box("small","bf-scroll-hint","Прокрутите формулу вправо");
  hint.hidden=true;
  wrap.append(viewport,hint);
  const a=x.arithmetic;
  if(a){
    const summary=box("div","bf-checks");
    const readable=s=>s.replace(".",",");
    summary.append(tile("В источнике",readable(a.printed)),tile("По подстановке",readable(a.calculated)),
      tile("Результат",({exact:"Совпадает",rounded:"С округлением",review:"Сверить точность"})[a.status]));
    wrap.append(summary);
  }
  return wrap;
}
function story(demo){
  const panel=box("section","bf-case");
  panel.append(box("small","dg-eyebrow","Синтетический пример"),box("h3","",demo.title),box("p","",demo.description));
  const table=box("table"),head=table.createTHead().insertRow(),body=table.createTBody();
  for(const s of demo.columns) head.append(box("th","",s));
  for(const [i,values] of demo.rows.entries()){
    const tr=body.insertRow();
    if(i===(demo.highlight??demo.rows.length-1))tr.classList.add("bf-highlight");
    for(const s of values)tr.append(box("td","",s));
  }
  const clip=box("div","bf-clip");clip.append(table);clip.tabIndex=0;
  panel.append(clip,box("p","bf-verdict",demo.conclusion));
  return panel;
}
function detailView(info,follow){
  const article=box("div","bf-detail");
  article.dataset.selected=info.id;
  const labels=box("div","bf-labels");
  labels.append(box("b","",info.reference),box("span","",chapters[info.chapter.slice(0,3)]||info.chapter),
    box("span","",kinds[info.kind]));
  if(info.review)labels.append(box("strong","bf-review","Сверить трактовку"));
  const heading=box("h2","",info.ru);
  const en=box("p","bf-en",info.en);en.lang="en";
  article.append(labels,heading,en);
  const expressions=info.expressions;
  if(info.kind==="illustration")article.append(box("p","bf-notice","Это пример из публикации. Его числа не используются как лимиты."));
  if(!expressions.length)article.append(box("p","bf-notice","На этой странице опубликована схема. Откройте оригинал для просмотра ветвей и условий."));
  for(const x of expressions)article.append(equationCard(x));
  const links=box("div","bf-links");
  const meta=box("span","","Глава действует с "+info.effective.split("-").reverse().join("."));
  const pp=info.page===info.last?info.page:info.page+"–"+info.last;
  links.append(meta);
  if(info.local_pdf)links.append(anchor("Снимок · с. "+pp,"/api/agent/basel.pdf#page="+info.page));
  else links.append(box("span","","Снимок · с. "+pp));
  if(/^https:\/\/www\.bis\.org\/committees\/bcbs\/basel-framework\/standard\/[a-z]{3}\/\d{2}\/inforce\/[\d-]+\/published\/[\d-]+#[\w.-]+$/.test(info.url)){
    links.append(anchor("Пункт на BIS ↗",info.url));
  }
  article.append(links);
  if(info.reconstruction){
    const x=info.reconstruction;
    article.append(box("h3","bf-sub","Если сохранить промежуточную точность"),equationCard(x),
      box("p","bf-notice","Возможное объяснение по "+x.references.join(", ")+". Оригинал сохранён. Политику округления следует подтвердить отдельно."));
  }
  if(expressions.length){
    const source=box("details","bf-text");
    source.append(box("summary","","Обозначения и текстовая запись"));
    for(const x of expressions){
      if(x.inputs.length)source.append(box("p","","Входы и индексы · "+x.inputs.join(", ")));
      source.append(box("code","",x.text));
    }
    source.append(box("p","","pct — проценты, mean — среднее, abs — модуль, sum — суммирование. Переменные определяются в пределах конкретного расчёта."));
    article.append(source);
  }
  for(const demo of info.cases)article.append(story(demo));
  if(info.related.length){
    const strip=box("section","bf-near");
    strip.append(box("h3","","Связанные записи"));
    const grid=box("div");
    for(const other of info.related){
      const b=btn("",()=>follow(other),"bf-chip");
      b.dataset.key=other.id;
      b.append(box("small","",other.reference+" · "+kinds[other.kind]),box("b","",other.ru));
      grid.append(b);
    }
    strip.append(grid);article.append(strip);
  }
  article.append(box("p","bf-credit","Неофициальная интерпретация DataGuard. BIS не гарантирует точность и полноту перевода. Справочный режим. Проверки не включаются."));
  return article;
}

export function setupBasel(api){
  const root=by("dialog"),query=by("query"),section=by("section"),group=by("group");
  const list=by("list"),reading=by("reading"),paging=by("paging");
  const limit=20;
  let timer,active,version=0,sectionsLoaded=false,suggested=false;
  const endpoint="rules/basel-formulas";
  function fitMath(){
    if(!root.open||!reading.clientWidth)return;
    for(const viewport of reading.querySelectorAll(".bf-math-scroll")){
      const math=viewport.querySelector("math");
      if(math){
        math.style.fontSize="";
        const width=math.getBoundingClientRect().width;
        if(width>viewport.clientWidth){
          const ratio=(viewport.clientWidth-4)/width;
          math.style.fontSize=Math.max(18,Math.floor(parseFloat(getComputedStyle(math).fontSize)*ratio))+"px";
        }
      }
      viewport.nextElementSibling.hidden=viewport.scrollWidth<=viewport.clientWidth+1;
    }
  }
  new ResizeObserver(fitMath).observe(reading);
  function cancel(){
    clearTimeout(timer);
    version++;
    active?.abort();
  }
  function clear(){
    cancel();
    if(root.open)root.close();
    for(const node of [list,reading,paging,by("cases"),by("count")])node.replaceChildren();
    by("form").reset();root.classList.remove("bf-focused");paging.hidden=true;
  }
  function failure(id){
    if(id!==version||!root.open)return;
    reading.replaceChildren(box("p","bf-empty","Не удалось получить расчёт. Повторите поиск."));
    by("count").textContent="Ошибка загрузки";
  }
  function follow(item){
    suggested=true;
    section.value="";group.value="";query.value=item.reference;
    load(0,item.id,true);
  }
  async function pick(key,focus=false){
    cancel();
    const id=version;
    active=new AbortController();
    reading.replaceChildren();
    for(const b of list.children)b.setAttribute("aria-current",String(b.dataset.key===key));
    try{
      const data=await api(endpoint,{key},active.signal);
      if(id!==version||!root.open||data.id!==key)return;
      const back=btn("‹   К списку",()=>{root.classList.remove("bf-focused");query.focus();},"bf-back");
      reading.replaceChildren(back,detailView(data,follow));
      reading.scrollTop=0;
      if(focus){
        root.classList.add("bf-focused");
        reading.focus({preventScroll:true});
      }
      fitMath();
    }catch{failure(id);}
  }
  function caseButtons(items){
    const labels={"mr2-cap":"Два пути к OV1","cms1-basis":"Стандартная база CMS1","book-sign":"Знак и среднее в OR2",
      "rwa-floor":"Нижняя граница RWA","bic-slabs":"Диапазоны бизнес-индикатора"};
    const titles=items.map((d,i)=>{
      const b=btn("",()=>{suggested=true;query.value=d.key;section.value="";group.value="";load(0,d.key,true);});
      b.append(box("small","",String(i+1).padStart(2,"0")),box("span","",labels[d.id]||d.title),box("span","","↗"));
      b.title=d.title;
      return b;
    });
    by("cases").replaceChildren(...titles);
  }
  async function load(offset=0,preferred="",focus=false){
    cancel();
    const id=version;
    active=new AbortController();
    list.replaceChildren();reading.replaceChildren();paging.hidden=true;
    by("count").textContent="Ищу…";
    try{
      const page=await api(endpoint,{query:query.value.trim(),group:group.value||null,
        section:section.value||null,limit,offset},active.signal);
      if(id!==version||!root.open)return;
      if(!sectionsLoaded){
        for(const [code,n] of Object.entries(page.sections))section.add(new Option(code+" · "+n,code));
        sectionsLoaded=true;caseButtons(page.cases);
      }else if(!by("cases").children.length)caseButtons(page.cases);
      by("edition").textContent="Снимок "+page.snapshot.split("-").reverse().join(".")+"   ·   "+page.records+" записей";
      by("count").textContent="Найдено "+page.total;
      if(!page.total){
        list.append(box("p","bf-empty","Совпадений не найдено. Проверьте номер пункта или снимите фильтры."));
        root.classList.remove("bf-focused");return;
      }
      for(const row of page.items){
        const b=btn("",()=>pick(row.id,true));
        b.dataset.key=row.id;
        const topline=box("div");
        topline.append(box("span","",row.reference),box("small","",row.review?"Сверка":kinds[row.kind]));
        b.append(topline,box("b","",row.ru));
        list.append(b);
      }
      list.scrollTop=0;
      if(page.total>limit){
        const prev=btn("←",()=>load(offset-limit),"dg-icon-btn"),next=btn("→",()=>load(offset+limit),"dg-icon-btn");
        prev.setAttribute("aria-label","Предыдущие записи");next.setAttribute("aria-label","Следующие записи");
        prev.disabled=!offset;next.disabled=offset+limit>=page.total;
        paging.replaceChildren(prev,box("span","",(offset+1)+"–"+(offset+page.items.length)+" из "+page.total),next);
        paging.hidden=false;
      }
      await pick(preferred||page.items[0].id,focus);
    }catch{failure(id);}
  }
  function open(key=null,ref="CRE31.5"){
    if(!root.open)root.showModal();
    suggested=true;
    query.value=ref;section.value="";group.value="";
    root.classList.toggle("bf-focused",Boolean(key));
    load(0,key||"CRE31-003",Boolean(key));
    if(!key)query.select();
  }
  by("open").addEventListener("click",()=>open());
  by("close").addEventListener("click",clear);
  by("form").addEventListener("submit",e=>{e.preventDefault();load();});
  query.addEventListener("input",()=>{
    suggested=false;
    cancel();by("count").textContent="Ищу…";reading.replaceChildren();list.replaceChildren();
    paging.hidden=true;timer=setTimeout(()=>load(),210);
  });
  for(const input of [section,group])input.addEventListener("change",()=>{
    if(suggested)query.value="";
    suggested=false;
    load();
  });
  by("reset").addEventListener("click",()=>{by("form").reset();load();query.focus();});
  root.addEventListener("cancel",e=>{e.preventDefault();clear();});
  return {open,clear};
}
