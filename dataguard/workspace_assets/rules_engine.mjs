// Portable public-catalog inference. The snapshot contains no workspace data.
function actNumbers(input,model) {
  const digits="[0-9]";
  const space="[\\s\\u200b\\u2060\\ufeff]";
  const expression=new RegExp("(?<![\\p{Letter}0-9_])((?:"+digits+space+"{0,6}){1,6})[-‐‑‒–—−﹣－\\u00ad]"+space+"{0,10}(Ф\\s*З|[МО]\\s*Р|[ИПУ])","giu");
  const docs=new Set();
  const text=input.replace(expression,(full,numeric,kind,at)=>{
    const pieces=numeric.trim().split(/[\s\u200b\u2060\ufeff]+/u).filter(Boolean);
    const prev=input.slice(Math.max(0,at-60),at);
    const tail=input.slice(at+full.length).match(/^[\p{Letter}0-9_]{1,24}/u)?.[0]||"";
    const upper=kind===kind.toUpperCase();
    const title=upper && /^[А-ЯЁ][а-яё]+$/u.test(tail);
    const sentence=upper && /^[а-яё]{2,}$/u.test(tail);
    const other=Boolean(tail && upper && !title && !sentence);
    const counter=/(?:^|\s)(?:пп?|пункт[а-я]*|подпункт[а-я]*|глав[а-я]*|стр[а-я]*|ст[а-я]*|ч|раздел[а-я]*|табл[а-я]*)\.?\s*$/iu.test(prev);
    const date=/\d[.,/]$/.test(prev);
    const year=x=>/^(?:19|20)\d{2}$/.test(x);
    const options=pieces.map((_,i)=>{
      const value=pieces.slice(i).join("");
      const joined=pieces.length-i>1;
      const inputs=[!tail,!i&&/[\p{Letter}\d_]$/u.test(prev),Math.min(pieces.length-i-1,2),value.length>4,i>0,
        !i&&joined&&counter,i===1&&counter,joined&&year(pieces[i]),i>0&&year(pieces[i-1]),
        !i&&joined&&date,i===1&&date,value.startsWith("0"),title,sentence,Boolean(tail&&!upper),other,
        Math.min(value.length,3),!i&&prev.trimEnd().endsWith("№"),/[\u00a0\u202f\u200b]/u.test(numeric),
        numeric.includes("\n"),/\d\s*[,;]\s*$/.test(prev)];
      const z=inputs.reduce((a,x,j)=>a+Number(x)*model.weights[j],model.intercept);
      return {id:value+"-"+kind.replace(/\s/g,"").toUpperCase(),score:1/(1+Math.exp(-z))};
    }).sort((a,b)=>b.score-a.score);
    if (options[0].score<.8 || options[1] && options[0].score-options[1].score<.3) return full;
    docs.add(options[0].id);
    return " ";
  });
  return {docs,text};
}

function grams(tokens) {
  const counts=new Map();
  function add(key) { counts.set(key,(counts.get(key)||0)+1); }
  for (let word of tokens) {
    if (word.length>=8) word=word.replace(/(ого|ыми|ами|ая|ей|ий|ый|ой|ую|ые|ых|ие|их|ов|ам|ом)$/u,"");
    add("="+word);
    const token="^"+word+"$";
    for (const n of [3,4]) for(let i=0;i<=token.length-n;i++) add(token.slice(i,i+n));
  }
  return counts;
}

function applicable(rule,day) {
  if (!day) return true;
  if (day<rule.valid_from||day>=rule.valid_to) return false;
  if (rule.report_dates) return rule.report_dates.includes(day);
  if (rule.scope==="vat") return ["03-31","06-30","09-30","12-31"].includes(day.slice(5));
  return rule.kind!=="formula"||day.endsWith("-12-31");
}

// Same delimiter, BOM, quoting and field order as the published CSV examples.
export function exampleCSV(sample,version) {
  if (!["normal","changed"].includes(version)||!Object.hasOwn(sample.normal,sample.column)) throw Error("Нет версии");
  function cell(s){
    if(typeof s!=="string"||/[\r\n\0]/.test(s)||(/^[=@+\-]/.test(s.trimStart())&&!/^-\d+(?:\.\d+)?$/.test(s))) throw Error("Недопустимое значение");
    return /[;"]/.test(s)?'"'+s.replaceAll('"','""')+'"':s;
  }
  const keys=Object.keys(sample.normal);
  const row=keys.map(k=>version==="changed"&&sample.column===k?sample.after:sample.normal[k]);
  return "\uFEFF"+keys.map(cell).join(";")+"\r\n"+row.map(cell).join(";")+"\r\n";
}

// Match the series before ranking words. A bare МСФО number can refer to either series.
const reference=/(?<![\p{Letter}0-9_])(IAS|IFRS|Ф\s*С\s*Б\s*У|П\s*Б\s*У|FSBU|PBU|М\s*(?:С\s*Ф|Ф\s*С)\s*О|MSFO)\s*\)?\s*[№\-–]?\s*([0-9]{1,4})(?:\s*\/\s*([0-9]{4}))?(?![0-9/])/giu;
function references(text){
  const found=[];
  for (const [,s,n,year] of text.matchAll(reference)){
    const raw=s.replace(/\s/g,"").toUpperCase();
    const family=({FSBU:"ФСБУ",PBU:"ПБУ",МФСО:"МСФО",MSFO:"МСФО"})[raw]||raw;
    for (const series of (family==="МСФО"?["IAS","IFRS"]:[family])) found.push({series,n,year});
  }
  return found;
}

function standards(text){
  const list=new Set();
  if (/(?<![\p{Letter}0-9_])(?:р\s*с\s*б\s*у|rsbu|ras|russian\s+gaap|ru\s+gaap|ф\s*с\s*б\s*у|п\s*б\s*у|fsbu|pbu)(?!\p{Letter})/iu.test(text)) list.add("rsbu");
  if (/(?<![\p{Letter}0-9_])(?:м\s*(?:с\s*ф|ф\s*с)\s*о|msfo|ifrs|ias(?=\s*[-№]?\s*\d))(?!\p{Letter})/iu.test(text)) list.add("ifrs_ru");
  return list;
}

function hasClause(parts,clause){
  if (!parts.length) return false;
  for (const [,a,b] of (clause||"").toUpperCase().matchAll(/(\d+[A-Z]?)(?:[–-](\d+))?/gu))
    if (parts.some(x=>x===a||(b&&Number(a)<=Number(x)&&Number(x)<=Number(b)))) return true;
  return false;
}

export function createSearch(data) {
  const stop=new Set(data.stop);
  const words=text=>(text.toLowerCase().replaceAll("ё","е").match(/[а-яa-z0-9]+/gu)||[])
    .filter(x=>((x.length>2 && x.length<=48)||/^[нnh]\d$/u.test(x))&&!stop.has(x))
    .map(x=>/[а-я]/u.test(x)?x.replace(/[acekopxy]/g,c=>"асекорху"["acekopxy".indexOf(c)]):x);
  const frequency=new Map();
  const rows=Object.entries(data.rules).map(([key,rule])=>{
    const counts=grams(words(rule.search_text));
    for (const k of counts.keys()) frequency.set(k,(frequency.get(k)||0)+1);
    return {key,rule,counts,sources:references(rule.document)};
  });
  function vector(counts) {
    const v=new Map();
    let norm=0;
    for (const [k,n] of counts) {
      const w=(1+Math.log(n))*(frequency.has(k)?Math.log((1+rows.length)/(1+frequency.get(k)))+1:2);
      v.set(k,w);
      norm+=w*w;
    }
    for (const [k,w] of v) v.set(k,w/(Math.sqrt(norm)||1));
    return v;
  }
  for (const row of rows) {
    row.vector=vector(row.counts);
    delete row.counts;
  }
  return (input,authority="",day="",standard="")=>{
    const q=input.trim().slice(0,200);
    const {docs,text}=actNumbers(q,data.model);
    const query=text.replace(/\d{4}-\d\d-\d\d|\d\d\.\d\d\.\d{4}|\d+(?:[.,]\d+)?\s*%/g," ");
    const refs=references(query),regimes=standards(query);
    const clauses=[...query.matchAll(/(?<![\p{Letter}0-9_])(?:пп?\.|пункт(?:а|е)?|para(?:graph)?\.?|§)\s*([0-9]{1,3}[a-z]?)\b/giu)].map(m=>m[1].toUpperCase());
    const ids=(query.replace(reference," ").match(/(?<![а-яa-z0-9])(?:[нhn]\s*\d+(?:[.,_]\d+)?|lex_gsib|total_capital|cet1|tier1|leverage|lex|lcr|nsfr|r?\d{3,4}(?:_c\d+)?)(?![а-яa-z0-9])/giu)||[])
      .map(x=>x.toUpperCase().replace(/\s/g,"").replace(/^[HN](?=\d)/,"Н").replace(/^R(?=\d)/,"").replace(/^(Н\d+)[_,]/u,"$1."));
    const tokens=words(query);
    const v=vector(grams(tokens));
    const parts=[...new Set(tokens)].map(x=>[...grams([x]).keys()]);
    const grouped=new Map();
    for (const {key,rule,sources,vector:doc} of rows) {
      if ((authority&&rule.authority!==authority)||!applicable(rule,day)) continue;
      if ((standard&&rule.standard!==standard)||(regimes.size&&!regimes.has(rule.standard))) continue;
      if (refs.length&&!sources.some(s=>refs.some(r=>s.series===r.series&&s.n===r.n&&(!r.year||s.year===r.year)))) continue;
      if (docs.size&&!docs.has(rule.document.split(" ")[0])) continue;
      if (!ids.every(id=>rule.codes.includes(id))) continue;
      let cosine=0,coverage=0;
      for (const [k,w] of v) cosine+=w*(doc.get(k)||0);
      for (const part of parts) {
        const overlap=part.filter(k=>doc.has(k)).length/part.length;
        if (overlap>=.43) coverage+=overlap/parts.length;
      }
      const score=(coverage?.68*cosine+.32*coverage:0)+(ids.length&&ids.includes(rule.fields[0])?.7:0)
        +(refs.length&&hasClause(clauses,rule.clause)?.6:0);
      if (q && !docs.size && !ids.length && !refs.length && score<.125) continue;
      const id=rule.property_id;
      if (!grouped.has(id)) grouped.set(id,{id,number:data.properties[id].number,score:0,cases:[]});
      const result=grouped.get(id);
      result.score=Math.max(score,result.score||0);
      result.cases.push(key);
    }
    return [...grouped.values()].sort((a,b)=>b.score-a.score||Number(a.number)-Number(b.number));
  };
}
