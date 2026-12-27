"""Offline developer tool. Install scikit-learn==1.8.0 only to refit the local model."""
import json
from .act_search import FEATURES, WEIGHTS, windows


def examples():
    # Keep out the published evaluation numbers. Never harvest queries or user files.
    for i,digits in enumerate("28 47 74 138 312 476 658 782 945 1823 3497 4726 6884".split()):
        for kind in ("П","И","У","ФЗ","ОР","МР"):
            target=digits+"-"+kind
            gaps=(" ","\u200b","\n","\u00a0")
            for j in range(len(digits)+1):
                gap=gaps[(i+j)%len(gaps)]
                split=(gap.join(digits) if j==len(digits) else (digits[:j]+gap+digits[j:]).strip(gap))
                for suffix in (""," выше.","приведены условия","Вступает в силу"):
                    yield split+"-"+kind+suffix, target
                yield "№ "+split+" ‑ "+kind.lower(),target
                yield "№ "+split+" — "+kind,target
                if 0<j<len(digits):
                    for word in ("раздел ","ст. ","пункт ","см. гл. 4, пункт "):
                        yield word+digits[:j]+" "+digits[j:]+"-"+kind,digits[j:]+"-"+kind
            for prefix in ("2024 ","в 1998 ","от 3.04.2009 ","п. 2.8 ","см. 4.12 ","пункт 7 ","ч. 24 ","стр. 1 "):
                yield prefix+target,target
            for ending in ("2","К","_а","ПРО","И","_2020"):
                yield target+ending,None
            for beginning in ("x","А","_","0","текст","Код"):
                yield beginning+target,None
            for word in ("роцесс","олучатель","роцент","оказатель"):
                yield target.lower()+word,None
            yield target.lower(),target
            yield "1, "+target,target
            yield "№ "+target+"затем банк",target
            yield "№ "+target+"Можно",target


def train():
    from sklearn.linear_model import LogisticRegression
    x,y=[],[]
    for text,expected in examples():
        for group in windows(text):
            for number,_,_,features in group:
                x.append(features)
                y.append(int(number==expected))
    estimator=LogisticRegression(C=3,solver="lbfgs",max_iter=1000,tol=1e-10).fit(x,y)
    return dict(features=FEATURES,weights=[round(float(v),7) for v in estimator.coef_[0]],
                intercept=round(float(estimator.intercept_[0]),7),rows=len(x),positives=sum(y))


if __name__=="__main__":
    result=train()
    WEIGHTS.write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print("Training pairs",result["rows"])
