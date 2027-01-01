"""Specific Basel reconciliations and applicability checks on normalized source data.

The operator selects a bank, entity scope and reporting basis before preview. Restrictions
are advisory, not a local law or authority to block an operation.
"""
from dataclasses import dataclass
from decimal import Decimal as D

from .basel_arithmetic import number, require, vector

ZERO = D(0)
ONE = D(1)


@dataclass(frozen=True)
class Metric:
    ref: str
    title: str
    formula: str
    inputs: str
    review: str
    check: object
    operator: str = "="
    start: str = "2026-01-01"


def nonnegative(x):
    v = number(x)
    require(v >= 0)
    return v


def positive(x):
    v = number(x)
    require(v > 0)
    return v


def flag(x):
    v = number(x)
    require(v in (0,1))
    return bool(v)


def ratio(num,den):
    return lambda r: number(r[num])/positive(r[den])*100


def floor(r):
    rate = {"2026":D("0.65"), "2027":D("0.70")}[str(r["date"])[:4]]
    first = nonnegative(r["RWA_pre"])
    base = max(first, rate*nonnegative(r["RWA_standard"]))
    return min(base, D("1.25")*first) if flag(r["cap_authorised"]) else base


def conservation(r):
    eligible = number(r["eligible_cet1_pct"])
    extra = nonnegative(r["countercyclical_pct"])
    require(eligible >= D("4.5") and extra <= D("2.5") and not flag(r["other_buffers"]))
    quartile = (eligible - D("4.5")) * 4 / (D("2.5")+extra)
    return D(next((fraction for limit, fraction in enumerate((100,80,60,40),1) if quartile <= limit), 0))


def operational(r):
    require(r["currency"]=="EUR" and r["unit"]=="billions")
    bi = positive(r["BI"])
    bic = D("0.12")*min(bi,ONE) + D("0.15")*min(max(bi-1,ZERO),29) + D("0.18")*max(bi-30,ZERO)
    policy = r["loss_policy"]
    if policy == "bucket1":
        require(bi <= 1)
        return bic
    if policy == "fixed":
        require(flag(r["supervisory_decision"]))
        return bic
    require(policy in ("standard","initial","include_bucket1","short_history"))
    require(flag(r["quality_confirmed"]))
    if policy == "include_bucket1":
        require(bi <= 1 and flag(r["supervisory_decision"]))
    else:
        require(bi > 1)
    losses = vector(r["losses"])
    require(min(losses)>=0)
    if policy == "initial":
        require(5 <= len(losses) < 10 and flag(r["first_application"]))
    elif policy == "short_history":
        require(len(losses)<5 and flag(r["supervisory_decision"]))
    else:
        require(len(losses)==10)
    lc = 15*sum(losses)/len(losses)
    ilm = (ONE.exp()-1+(lc/bic)**D("0.8")).ln() if lc!=bic else ONE
    if policy == "short_history":
        require(ilm>1)
    return bic*ilm


def large_exposure(r):
    # Exempt exposures and exposures measured before mitigation must not enter this comparison.
    require(flag(r["eligible_net"]) and not flag(r["exempt"]))
    cap = D(".15") if flag(r["bank_gsib"]) and flag(r["counterparty_gsib"]) else D(".25")
    return cap*positive(r["Tier1"])


def gsib(r):
    require(number(r["previous_year"]) == int(str(r["date"])[:4])-1)
    require(r["currency"]=="EUR" and r["unit"]=="billions" and flag(r["insurance_included"]))
    amount = nonnegative(r["prior_exposure"])
    selected, previous = flag(r["sample_by_supervisor"]), flag(r["prior_gsib"])
    # Scope test for the full data submission, not the capital surcharge or G-SIB status.
    return D(int(amount>350 or selected or previous))


def liquidity(r):
    hqla = nonnegative(r["HQLA"])
    outflows = positive(r["outflows_30d"])
    inflows = nonnegative(r["inflows_30d"])
    return 100*hqla/(outflows-min(inflows,D("0.75")*outflows))


def eve(r):
    shocks = vector(r["eve_declines"])
    require(len(shocks)==6)
    return max(ZERO,max(shocks))*100/positive(r["Tier1"])


def credit_scope(r):
    loans, debt = nonnegative(r["loans_default"]), nonnegative(r["debt_default"])
    extra = nonnegative(r["off_balance_default"])
    return loans+debt+(extra if flag(r["cr2_includes_off_balance"]) else ZERO)


def rollforward(r):
    start, new = nonnegative(r["opening"]), nonnegative(r["new_defaults"])
    cured, written = number(r["cured_signed"]), number(r["written_off_signed"])
    require(cured<=0 and written<=0)
    return nonnegative(start+new+cured+written+number(r["other_signed"]))


def tlac(r):
    require(number(r["deductions_signed"])<=0)
    return nonnegative(r["capital_net"])+nonnegative(r["other_after_cap"])+number(r["deductions_signed"])


def tlac_after(r):
    a,b = number(r["intergroup_signed"]),number(r["own_signed"])
    require(a<=0 and b<=0)
    return nonnegative(r["before_deductions"])+a+b+number(r["other_adjustments_signed"])


def area(r):
    parts = vector(r["net_exposures"])
    require(min(parts)>=0)
    return sum(parts)/positive(r["Tier1"])*100


def coverage(r):
    require(flag(r["same_regulatory_scope"]))
    return nonnegative(r["Tier1"])+nonnegative(r["Tier2"])


def market_zone(r):
    corr, ks = number(r["rank_correlation"]), nonnegative(r["ks"])
    require(-1<=corr<=1 and ks<=1)
    return D(2 if corr<D(".70") or ks>D(".12") else 0 if corr>D(".80") and ks<D(".09") else 1)


METRICS = {
    "floor": Metric("RBC90.1","Итоговые RWA после переходного ограничения",
        "RBC20.4, RBC90.1–2 · max(RWA_pre, ставка × RWA_standard) с учётом решения надзора",
        "RWA_pre RWA_standard cap_authorised",
        "Ставка 65% в 2026 и 70% в 2027. Только при cap_authorised=1 применяется потолок 125% RWA_pre.", floor),
    "conserve": Metric("RBC30.17","Минимальная доля сохраняемой прибыли",
        "RBC30.4, RBC30.17 · квартиль буфера над 4,5% → 100, 80, 60, 40 или 0%",
        "eligible_cet1_pct countercyclical_pct other_buffers",
        "На дату распределения. CET1 после покрытия дефицита Tier 1, общего капитала и TLAC. "
        "Контрциклическая надбавка от 0 до 2,5 п.п. Другие надбавки исключены. Показатели в процентах.",
        conservation,">="),
    "operational": Metric("OPE25.10","Операционный риск по подтверждённой истории потерь",
        "OPE25.7–13 · ORC = BIC × ILM с учётом периода наблюдения",
        "BI losses loss_policy first_application quality_confirmed supervisory_decision",
        "EUR, billions. Потери после возмещений по полным годам в массиве JSON. standard — 10 лет, initial — "
        "первое применение и 5–9 лет, bucket1 — BI ≤ 1. Для fixed, include_bucket1 и short_history нужно "
        "подтверждённое решение надзора. Специальные исключения проверяются отдельно.", operational, start="2027-01-01"),
    "loss_min": Metric("OPE25.13","Нижняя граница ORC при несоответствии данных о потерях",
        "ORC ≥ BIC","BIC","Только при подтверждённом несоответствии стандартам данных. "
        "Возможны дополнительные требования надзора.",lambda r: positive(r["BIC"]),">="),
    "limit": Metric("LEX20.1","Лимит на контрагента или группу связанных контрагентов",
        "Σ чистых экспозиций ≤ Tier1 × (15% для двух G-SIB, иначе 25%)",
        "Tier1 bank_gsib counterparty_gsib eligible_net exempt",
        "reported — сумма по одной группе после разрешённого снижения риска. Исключения и специальные "
        "периметры проверяются до расчёта.",large_exposure,"<="),
    "net_share": Metric("LEX20.1","Пересчёт доли чистых экспозиций",
        "100 × Σ net_exposures / Tier1","Tier1 net_exposures",
        "В процентах. Передайте полный ряд чистых экспозиций одной группы в массиве JSON.",area),
    "submission": Metric("SCO40.32","Периметр представления полного набора данных для G-SIB",
        "SCO40.32–35 · прошлый год > 350 млрд EUR или надзорная выборка или прежний G-SIB",
        "previous_year prior_exposure insurance_included sample_by_supervisor prior_gsib",
        "На 2027 год берётся окончание 2026 года, включая страховые дочерние организации. EUR, billions. "
        "reported — признак включения 0 или 1. Это проверка периметра представления данных.",gsib,start="2027-01-01"),
    "lcr": Metric("LCR40.1","LCR с ограничением притока",
        "100 × HQLA / (отток − min(приток, 75% оттока))","HQLA outflows_30d inflows_30d",
        "В процентах. После применения коэффициентов притока и оттока за 30 дней. "
        "Нужны допустимые ликвидные активы и обычная методика без специальных исключений.",liquidity),
    "eve": Metric("SRP31.82","Максимальное снижение EVE по шести сценариям",
        "100 × max(0, ΔEVE₁ … ΔEVE₆) / Tier1","Tier1 eve_declines",
        "В процентах. Положительное число означает уменьшение EVE. Ряд из шести надзорных шоков в JSON. "
        "При достижении 15% DataGuard запрашивает сверку национального критерия.",eve),
    "zone": Metric("MAR32.42","Зона теста атрибуции прибыли и убытков",
        "0 — зелёная, 1 — промежуточная, 2 — красная","rank_correlation ks",
        "Один торговый стол, коэффициент Спирмена и статистика Колмогорова–Смирнова в долях.",market_zone),
    "defaults": Metric("DIS40.2","Сверка дефолтных требований между CR1 и CR2",
        "CR2 6/a = кредиты + долговые бумаги + согласованный внебалансовый периметр",
        "loans_default debt_default off_balance_default cr2_includes_off_balance",
        "Только сопоставимые формы на одну дату. При включении внебалансовых требований в CR2 "
        "подтвердите решение надзора. reported — остаток CR2.",credit_scope),
    "movement": Metric("DIS40.2","Движение дефолтных требований CR2",
        "CR2 6/a = Σ строк 1–5 с исходными знаками",
        "opening new_defaults cured_signed written_off_signed other_signed",
        "Уменьшения уже отрицательные, прочие изменения со знаком. Начало и конец одного периода.",rollforward),
    "tlac": Metric("DIS25.3","Сверка итоговых средств TLAC",
        "TLAC = капитал нетто + допустимые прочие инструменты после лимита + вычеты со знаком",
        "capital_net other_after_cap deductions_signed",
        "Только для сопоставимого периметра урегулирования TLAC1. Инструменты уже ограничены, вычеты отрицательны.",tlac),
    "tlac_before": Metric("DIS25.3","TLAC1 до вычетов",
        "TLAC до вычетов = регуляторный капитал + прочие инструменты после лимита",
        "capital_net other_after_cap","Периметр урегулирования TLAC1 и допустимые инструменты после ограничений.",
        lambda r: nonnegative(r["capital_net"])+nonnegative(r["other_after_cap"])),
    "tlac_after": Metric("DIS25.3","TLAC1 после вычетов",
        "TLAC после вычетов = TLAC до вычетов + вычеты со знаком + прочие корректировки",
        "before_deductions intergroup_signed own_signed other_adjustments_signed",
        "Вычеты уже отрицательные, прочие корректировки со знаком. Одно и то же раскрытие TLAC1.",tlac_after),
    "capital": Metric("CAP10.2","Состав совокупного капитала",
        "Капитал = Tier1 + Tier2","Tier1 Tier2 same_regulatory_scope",
        "Оба уровня после регуляторных корректировок. Единый надзорный периметр.",coverage),
}
for key, ref, title, first, second in (
        ("cet1","RBC20.1","Доля базового капитала CET1","CET1","RWA"),
        ("tier1","RBC20.1","Доля капитала первого уровня","Tier1","RWA"),
        ("total","RBC20.1","Совокупная достаточность","Capital_total","RWA"),
        ("leverage","LEV20.3","Финансовый рычаг","capital_measure","exposure_measure"),
        ("nsfr","NSF20.2","Стабильное фондирование","ASF","RSF")):
    METRICS[key] = Metric(ref,title,f"100 × {first} / {second}",first+" "+second,
                          "reported в процентах. Числитель и знаменатель относятся к одному периметру.",ratio(first,second))
