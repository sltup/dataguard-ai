"""Synthetic examples of interpretation risks. Pure local arithmetic, no customer inputs."""

from datetime import date
from decimal import Decimal, localcontext
import re


def _amount(raw):
    if (type(raw) not in (int,str) or len(str(raw))>40
            or not re.fullmatch(r"-?\d{1,12}(?:\.\d{1,10})?",str(raw),re.ASCII)):
        raise ValueError("A finite amount is required")
    return Decimal(raw)


def market(standardised):
    """Fixed eligible desks, changing portfolio diversification. All legs in the same units."""
    all_desks=_amount(standardised)
    if all_desks<0:
        raise ValueError("A nonnegative capital amount is required")
    model=max(22+28,Decimal("1.5")*30+15)
    default=max(20,18)
    ima=model+default
    amber,green,eligible,other=50,50,100,20
    k=Decimal("0.5")*amber/(amber+green)
    surcharge=k*max(0,eligible-ima)
    subtotal=ima+surcharge
    total=min(subtotal+other,all_desks)+max(0,ima-eligible)
    return dict(IMA=ima,k=k,Surcharge=surcharge,MR2_r12=subtotal,MR2_r13=other,
                MR2_r15=all_desks,MR2_r16=total,DIS20=subtotal,DIS50=total-other,
                CMS1_DIS21_hypothesis=subtotal*Decimal("12.5"),CMS1_DIS50=all_desks*Decimal("12.5"))


def books(trading,banking):
    """Compare FC with a common grouping mistake on exactly three aligned financial years."""
    if any(not isinstance(s,(list,tuple)) or len(s)!=3 for s in (trading,banking)):
        raise ValueError("Three annual results for both books are required")
    a,b=([_amount(v) for v in column] for column in (trading,banking))
    return (sum(map(abs,a))+sum(map(abs,b)))/3,(abs(sum(a))+abs(sum(b)))/3


def _print(number):
    return format(number.normalize(),"f").replace(".",",") if number else "0"


PHASE = ("0.50","0.55","0.60","0.65","0.70","0.725")


def output_floor(day, nominated, standard, cap=None):
    """Compare RBC20.4 and both RBC90 branches on one already aligned regulatory perimeter."""
    if not isinstance(day,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",day):
        raise ValueError("An ISO reporting date is required")
    year = date.fromisoformat(day).year
    before, base = _amount(nominated), _amount(standard)
    if (year<2023 or min(before,base)<0 or cap is not None and type(cap) is not bool
            or cap and year>=2028):
        raise ValueError("Check date, aligned input amounts and national discretion")
    rate = Decimal(PHASE[min(year,2028)-2023])
    floor = rate*base
    uncapped = max(before,floor)
    capped = min(uncapped,Decimal("1.25")*before) if year<2028 else None
    unknown = cap is None and capped is not None and capped!=uncapped
    return dict(rate=rate, floor=floor, uncapped=uncapped, capped=capped,
                amount=None if unknown else capped if cap else uncapped,
                review=unknown,automatic=False)


def operational(bi,losses,policy="standard"):
    """OPE25 teaching case. All amounts are EUR billions, years are complete, losses eligible."""
    if (not isinstance(losses,(list,tuple)) or len(losses)>10
            or policy not in ("standard","transition","fixed")):
        raise ValueError("Check the loss series and policy")
    bi = _amount(bi)
    annual = [_amount(v) for v in losses]
    if bi<=0 or any(v<0 for v in annual):
        raise ValueError("Positive BI and nonnegative annual losses required")
    first = min(bi,1)*Decimal("0.12")
    second = min(max(bi-1,0),29)*Decimal("0.15")
    third = max(bi-30,0)*Decimal("0.18")
    bic = first+second+third
    lc = None
    if policy=="fixed" or bi<=1:
        ilm = Decimal(1)
    elif len(annual)==10 or policy=="transition" and len(annual)>=5:
        with localcontext() as ctx:
            ctx.prec = 42
            lc = 15*sum(annual)/len(annual)
            ilm = (Decimal(1).exp()-1+(lc/bic)**Decimal("0.8")).ln() if lc!=bic else Decimal(1)
    else:
        # A missing year is not a zero loss. This demonstration cannot infer
        # eligibility, supervisory treatment or whether there is an exception.
        ilm = None
    orc = bic*ilm if ilm is not None else None
    return dict(bands=(first,second,third),BIC=bic,LC=lc,ILM=ilm,ORC=orc,
                RWA_op=orc*Decimal("12.5") if orc is not None else None,
                review=ilm is None,automatic=False)


def cases():
    paths=[market(v) for v in ("120","105","92")]
    a,b=[90,-90,0],[0,0,0]
    correct,incorrect=books(a,b)
    floors=[output_floor(f"{year}-12-31",76,140) for year in range(2025,2029)]
    slabs=[(v,operational(v,[],policy="fixed")) for v in ("1","1.01","30","35")]
    return [
        dict(id="mr2-cap",kind="illustration",automatic=False,
             title="Одна ячейка OV1, два пути через MR2",
             sources=["DIS20-B00205","DIS50-B00109","DIS50-B00103","DIS50-B00107",
                      "MAR33-006","MAR33-007","MAR33-008","MAR33-009","MAR33-013"],
             description="Синтетический срез. C_A = max(22 + 28, 1,5 × 30 + 15) = 60. DRC = max(20, 18) = 20. "
                         "Стандартные суммы по зелёным и жёлтым подразделениям по 50, вместе 100. "
                         "При k = 0,25 надбавка равна 5. Строка 12 равна 85, строка 13 — 20. "
                         "Меняем только стандартный расчёт по всем подразделениям.",
             columns=["MR2 · 15","MR2 · 16","OV1 · 22/c по DIS20","OV1 · 22/c по DIS50","Разность"],
             rows=[[_print(r[k]) for k in ("MR2_r15","MR2_r16","DIS20","DIS50")]
                   +[_print(r["DIS20"]-r["DIS50"])] for r in paths],
             conclusion="При ограничении совокупного капитала до 92 один путь даёт 85, другой — 72. "
                        "Сверить редакцию формы, состав подразделений и порядок применения ограничения. "
                        "Обе трактовки требуют рассмотрения. Суммы источника не меняются."),
        dict(id="cms1-basis",kind="illustration",automatic=False,
             title="Какая строка MR2 питает стандартную базу CMS1",
             sources=["DIS21-B00070","DIS21-B00053","DIS50-B00113","DIS50-B00106","DIS50-B00103"],
             description="Синтетический срез из примера OV1. DIS21 указывает на 12/a. "
                         "Здесь только для сравнения считаем 12/a итогом 12. DIS50 ссылается на строку 15. "
                         "Составные части приводим к RWA множителем 12,5.",
             columns=["MR2 · 12","MR2 · 15","CMS1 · 5/d по гипотезе DIS21","CMS1 · 5/d по DIS50"],
             rows=[[_print(r[k]) for k in ("MR2_r12","MR2_r15","CMS1_DIS21_hypothesis","CMS1_DIS50")]
                   for r in paths],
             conclusion="Нужно определить смысл колонки 12/a в конкретной версии и проверить исключение DIS50 "
                        "для SEC-IRBA или SEC-IAA по риску дефолта секьюритизации торговой книги. "
                        "Неподтверждённое соответствие остаётся на разборе."),
        dict(id="book-sign",kind="illustration",automatic=False,
             title="Изменение знака результата скрывает операционный риск",
             sources=["OPE25-005","DIS60-B00085","OPE25-002","DIS60-B00088"],
             description="Три последовательных года одной организации, суммы в млн денежных единиц. "
                         "В строке 3 OR2 нужен финансовый компонент FC. Порядок уточняет сноска 1 к OPE25.5.",
             columns=["Год","Торговая книга","Банковская книга","Сумма модулей за год"],
             rows=[[str(2023+i),str(x),str(y),str(abs(x)+abs(y))] for i,(x,y) in enumerate(zip(a,b))],
             conclusion=f"Среднее годовых модулей даёт {_print(correct)}. "
                        f"Если сначала усреднить прибыли и убытки, получится {_print(incorrect)}. "
                        "Проверить знак, год, книгу и порядок группировки. Пропущенный год не заменять нулём."),
        dict(id="rwa-floor",kind="illustration",automatic=False,
             title="Когда дата и решение надзора меняют RWA",
             sources=["RBC20-B00010","RBC20-B00011","RBC20-B00015","RBC90-B00001",
                      "RBC90-B00006","RBC90-B00007","RBC90-B00008","RBC90-B00009","RBC90-B00010"],
             description="Расчёт на конец каждого года. Как в учебном примере RBC20.13, сумма выбранных "
                         "подходов равна 76, стандартная база равна 140. Сравним с переходным ограничением "
                         "прироста на 25% и без него. Национальное решение нужно подтвердить отдельно.",
             columns=["Год","Доля базы","Нижняя граница","Без ограничения","С ограничением"],highlight=2,
             rows=[[str(2025+i),_print(r["rate"]*100)+"%",_print(r["floor"]),_print(r["uncapped"]),
                    _print(r["capped"]) if r["capped"] is not None else "Не применяется"]
                   for i,r in enumerate(floors)],
             conclusion="В 2027 году получаются 98 и 95. Дата отчёта известна, решение надзора неизвестно. "
                        "Для выбора суммы нужно проверить юрисдикцию и применимые переходные положения."),
        dict(id="bic-slabs",kind="illustration",automatic=False,
             title="Почему один коэффициент на весь BI завышает BIC",
             sources=["OPE25-B00013","OPE25-B00016","OPE25-B00017","OPE25-B00018","OPE25-B00019"],
             description="Суммы в млрд евро. Каждый коэффициент применяется только к своей части "
                         "бизнес-индикатора. Сравним витрины по обе стороны от границ.",
             columns=["BI","До 1 · 12%","Свыше 1 до 30 · 15%","Свыше 30 · 18%","BIC"],
             rows=[[v.replace(".",","),*map(_print,r["bands"]),_print(r["BIC"])] for v,r in slabs],
             conclusion="При BI 35 получаем 5,37. Применение 18% ко всей сумме даёт 6,30. "
                        "Разность 0,93 требует сверки единиц и границ диапазонов."),
    ]
