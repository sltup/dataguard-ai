"""Synthetic examples of interpretation risks. Pure local arithmetic, no customer inputs."""

from decimal import Decimal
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


def cases():
    paths=[market(v) for v in ("120","105","92")]
    a,b=[90,-90,0],[0,0,0]
    correct,incorrect=books(a,b)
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
    ]
