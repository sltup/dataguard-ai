"""Reproducible, offline retrieval evaluation. Never reads questions or client tables."""
from collections import Counter
import json
import re
from .act_search import accepted
from .discovery import readings
from .train_act_search import examples


def variants(n,s):
    code=n+"-"+s
    yield n+"- "+s
    yield n+" — "+s.lower()
    yield n+"‑"+s+"Текст положения"
    yield n+"-"+s+"следующий абзац"
    yield n+"\n‐\n"+s
    yield n[0]+" "+n[1:]+"-"+s
    yield "\u202f".join(n)+"-"+s
    yield "пункт 5 "+code
    yield "от 25.04.2002 "+code
    yield "№ "+n[:-1]+"\u200b"+n[-1]+" — "+s+"установлено"
    for idx,char in enumerate(n):
        if char in "0136":
            yield n[:idx]+dict(zip("0136","ОIЗб"))[char]+n[idx+1:]+"-"+s
            break


def audit(numbers):
    training={x.split("-")[0] for _,x in examples() if x}
    kept={code for code in numbers if code and re.fullmatch(r"[1-9][0-9]{1,3}-(?:И|П|У|ФЗ|МР|ОР)",code)
          and code.split("-")[0] not in training}
    clean,noise,negative=Counter(),Counter(),Counter()
    for code in sorted(kept):
        n,s=code.split("-")
        for group,texts in ((clean,[code]),(noise,variants(n,s))):
            for text in texts:
                proposed={x.number for x in accepted(text)}
                all_codes={x for x,_,_ in readings(text)}
                group["total"]+=1
                group["literal"]+=int(code in text)
                group["top"]+=int(proposed=={code})
                group["wrong"]+=int(bool(proposed-{code}))
                group["retrieved"]+=int(code in all_codes)
        for text in ("Ключ"+code,"x"+code,code+"2",code+"_x",code+"XX",code.lower()+"оказатель"):
            negative["total"]+=1
            negative["false_accepted"]+=int(bool(list(accepted(text))))
    return dict(held_out_numbers=len(kept),clean=dict(clean),noise=dict(noise),distractors=dict(negative))


if __name__=="__main__":
    from .cbr import ROOT, connection
    with connection(ROOT) as db:
        data=audit([x[0] for x in db.execute("SELECT DISTINCT number FROM acts")])
    print(json.dumps(data,ensure_ascii=False,indent=2))
