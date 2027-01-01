"""Reconciliations requiring multiple observations, discrete choices or external valuations.

Each input represents one documented risk calculation for one object. No instrument is
priced here. A bank supplies the aligned observations and the authorised calibration.
"""
from bisect import bisect_right
from decimal import Decimal as D

from .basel_arithmetic import number, require, vector
from .basel_metrics import Metric, ONE, ZERO, flag, nonnegative, positive


def aligned(r, *names, size=None):
    rows = [vector(r[name]) for name in names]
    n = len(rows[0])
    require(all(len(s)==n for s in rows) and (size is None or n==size))
    return rows


def revaluation(shift):
    """Check the supplied factor move and divide the independently supplied PV change."""
    def calc(r):
        require(flag(r["prices_verified"]))
        base, shifted = number(r["factor_base"]), number(r["factor_shocked"])
        require(shifted == (positive(base)*(1+shift) if shift==D(".01") else base+shift))
        return (number(r["value_shocked"])-number(r["value_base"]))/shift
    return calc


def curvature_change(sign):
    def calc(r):
        require(flag(r["prices_verified"]))
        prices, moved, delta = aligned(r,"value_base","value_shocked","delta")
        rw = positive(r["risk_weight"])
        return -sum(b-a-sign*rw*d for a,b,d in zip(prices,moved,delta,strict=True))
    return calc


def cross(r, values, *, curvature=False):
    """Ordered pairs. The diagonal is omitted and every off-diagonal term occurs twice."""
    require(flag(r["correlations_verified"]))
    matrix = vector(r["correlations"])
    n = len(values)
    require(n*n == len(matrix))
    total = ZERO
    for i,x in enumerate(values):
        require(matrix[i*n+i]==ONE)
        for j in range(i):
            rho = matrix[i*n+j]
            require(-1<=rho<=1 and rho==matrix[j*n+i])
            if not (curvature and x<0 and values[j]<0):
                total += 2*rho*x*values[j]
    return total


def bucket(r):
    ws = vector(r["weighted_sensitivities"])
    return max(ZERO,sum(x*x for x in ws)+cross(r,ws)).sqrt()


def cva_bucket(r):
    ws,hedges = aligned(r,"weighted_sensitivities","weighted_hedges")
    variance = sum(x*x for x in ws)+cross(r,ws)+D(".01")*sum(x*x for x in hedges)
    require(variance>=0)
    return variance.sqrt()


def curvature_bucket(r):
    values = vector(r["curvature"])
    variance = sum(max(x,ZERO)**2 for x in values)+cross(r,values,curvature=True)
    return max(variance,ZERO).sqrt()


def curvature_selection(r):
    up,down = nonnegative(r["k_up"]), nonnegative(r["k_down"])
    x,y = aligned(r,"cvr_up","cvr_down")
    return D(int(up>down or (up==down and sum(x)>sum(y))))


def portfolios(kind):
    def calc(r):
        buckets, sums = aligned(r,"bucket_charges","bucket_sums")
        require(min(buckets)>=0)
        base = sum(x*x for x in buckets)
        if kind=="curvature":
            return max(ZERO,base+cross(r,sums,curvature=True)).sqrt()
        clipped = [max(-k,min(s,k)) for k,s in zip(buckets,sums,strict=True)]
        if kind=="cva":
            multiplier = number(r["m_cva"])
            require(multiplier==1 or (multiplier>1 and flag(r["multiplier_approved"])))
            variance = base+cross(r,clipped)
        else:
            multiplier = ONE
            variance = base+cross(r,sums)
            if variance<0:
                variance = base+cross(r,clipped)
        require(variance>=0)
        return multiplier*variance.sqrt()
    return calc


def maturity(r):
    require(positive(r["longest_original_years"])>1 and not flag(r["alternate_duration"]))
    times, ee, discounts = aligned(r,"times_years","expected_exposure","discounts")
    require(min(ee)>=0 and min(discounts)>0 and ONE in times and times[-1]>ONE)
    previous = current = front = back = ZERO
    for t,x,df in zip(times,ee,discounts,strict=True):
        require(t>previous)
        current = max(current,x)
        if t<=ONE:
            front += current*(t-previous)*df
        else:
            back += x*(t-previous)*df
        previous = t
    require(front>0)
    return min(D(5), (front+back)/front)


def sft_floor(r):
    lent, lent_floor = aligned(r,"lent","lent_floors")
    borrowed, borrowed_floor = aligned(r,"borrowed","borrowed_floors")
    require(min(lent)>0 and min(borrowed)>0 and min(lent_floor)>=0 and min(borrowed_floor)>=0)
    def weighted(values,floors):
        return sum(x/(ONE+f) for x,f in zip(values,floors,strict=True))/sum(values)
    # Compare without dividing by the portfolio floor, which can be negative.
    return D(int(sum(borrowed)*weighted(borrowed,borrowed_floor)>=sum(lent)*weighted(lent,lent_floor)))


def expected_shortfall(r):
    legs = vector(r["es_subsets"])
    require(len(legs)==4 and min(legs)>=0 and flag(r["nested_sets"]))
    first = nonnegative(r["es_portfolio"])
    return (first**2+sum(weight*value**2 for weight,value in zip((1,2,2,6),legs,strict=True))).sqrt()


def pnl(r):
    require(flag(r["same_trading_days"]))
    return aligned(r,"hpl","rtpl",size=250)


def rank_correlation(r):
    def ranks(seq):
        # Ties need an agreed convention. Never silently break a tie by file order.
        require(len(set(seq))==len(seq))
        positions = {x:D(i)-D("125.5") for i,x in enumerate(sorted(seq),1)}
        return [positions[x] for x in seq]
    x,y = map(ranks,pnl(r))
    return sum(a*b for a,b in zip(x,y,strict=True))/(sum(a*a for a in x)*sum(b*b for b in y)).sqrt()


def distribution(r):
    x,y = map(sorted,pnl(r))
    return max(abs(bisect_right(x,v)-bisect_right(y,v)) for v in set(x+y))*D(".004")


def surcharge_factor(r):
    sa,zones,approval = aligned(r,"sa_charges","pla_zones","desk_approved")
    require(min(sa)>=0 and all(z in (0,1,2) for z in zones))
    amber = eligible = ZERO
    for charge,zone,active in zip(sa,zones,approval,strict=True):
        if flag(active) and zone in (0,1):
            eligible += charge
            if zone==1:
                amber += charge
    require(eligible>0)
    return amber/(2*eligible)


def interest_shock(kind):
    def calc(r):
        direction = number(r["direction"])
        require(direction in (-1,1))
        value = direction*positive(r["magnitude_bp"])
        if kind=="parallel":
            return value
        years,x = nonnegative(r["midpoint_years"]),positive(r["decay"])
        require((x==4 or flag(r["decay_approved"])) and years/x<=1000)
        weight = (-years/x).exp()
        return value*(weight if kind=="short" else ONE-weight)
    return calc


SCENARIOS = "parallel_up parallel_down steepener flattener short_up short_down"


def eve_losses(r):
    require(flag(r["material_currencies"]) and flag(r["default_aggregation"]))
    shocks = aligned(r,*SCENARIOS.split())
    return max(sum(max(v,ZERO) for v in values) for values in shocks)


def ead(method):
    def calc(r):
        balance,limit = nonnegative(r["balance"]),positive(r["credit_limit"])
        factor = number(r["factor"])
        if method=="ulf":
            require(balance<limit and flag(r["stable_region"]))
            value = balance+factor*(limit-balance)
        elif method=="lf":
            value = factor*limit
        elif method=="bf":
            value = factor*positive(balance)
        else:
            value = balance+factor*limit
        require(value>=0)
        return value
    return calc


def cro(r):
    terms = vector(r["cr6_totals"])
    require(min(terms)>=0 and flag(r["same_scope"]))
    return sum(terms)-nonnegative(r["ov1_r5_a"])


def cr4(r):
    require(flag(r["same_scope"]))
    return nonnegative(r["cr5_converted_r11_d"])-nonnegative(r["cr4_r12_d"])


def stable_rate(r):
    require(flag(r["fully_insured"]) and flag(r["relationship_or_transactional"]))
    return D(3) if flag(r["reduced_rate_confirmed"]) else D(5)


def fallback_rw(r):
    require(not any([flag(r[f]) for f in ("sec_irba","sec_erba","sec_iaa","sec_sa")]))
    return D(1250)


def ilm_direction(r):
    lc,bic = nonnegative(r["loss_component"]),positive(r["bic"])
    require(flag(r["loss_formula_used"]))
    return D(int(lc>bic)-int(lc<bic))


def default_orc(r):
    years = number(r["years_available"])
    require(r["currency"]=="EUR" and r["unit"]=="billions" and 0<=years<5 and years==int(years))
    require(not flag(r["supervisory_exception"]) and flag(r["short_history_confirmed"]))
    return positive(r["bic"])


def fixed_ilm(r):
    require(flag(r["fixed_by_supervisor"]))
    return ONE


def percentile(r):
    # The published percentile does not by itself specify an interpolation convention.
    require(flag(r["calibration_confirmed"]))
    n = number(r["observation_count"])
    require(n==int(n) and n>0)
    samples = sorted(abs(v) for key in ("first_part","second_part") for v in vector(r[key]))
    require(len(samples)==n)
    if r["interpolation"]=="nearest_rank":
        return samples[(999*len(samples)-1)//1000]
    require(r["interpolation"]=="linear")
    index = D(".999")*(len(samples)-1)
    i = int(index)
    return samples[i]+(index-i)*(samples[i+1]-samples[i])


MATRIX = ("Плоский массив JSON содержит квадратную симметричную матрицу по строкам с единичной диагональю. "
          "Подтвердите параметры и одинаковый порядок факторов. До 60 факторов в этой сверке.")
VALUES = "value_base value_shocked factor_base factor_shocked prices_verified"
PRICES = ("Введите независимо полученные оценки до и после шока и уровни фактора в долях. "
          "prices_verified=1 подтверждает исходные оценки и неизменность остальных параметров.")
SERIES = "Массивы JSON упорядочены по одному ключу."
PNL = "Два ряда по 250 последних торговых дней в одинаковом порядке."
BUCKETS = "bucket_charges bucket_sums correlations correlations_verified"
SHAPE = "magnitude_bp direction midpoint_years decay decay_approved"
SHOCK = "Шок в базисных пунктах. Направление 1 или −1. Срок в годах, параметр затухания 4 либо одобренное значение."
ADDITIONAL = {}


def add(code, ref, title, formula, inputs, note, check, op="=", start="2026-01-01"):
    if code in ADDITIONAL:
        raise ValueError("Duplicate scenario")
    ADDITIONAL[code] = Metric(ref,title,formula,inputs,note,check,op,start)


for name,ref,title,bp in (
    ("crypto","SCO60.71","Криптоактивы группы 2a",False),
    ("rate","MAR21.19","Безрисковая ставка",True),
    ("spread","MAR21.20","Кредитный спред",True),
    ("equity","MAR21.21","Цена акции",False),
    ("repo","MAR21.22","Ставка репо по акциям",True),
    ("commodity","MAR21.23","Товарный фактор",False),
    ("fx","MAR21.24","Валютный курс",False),
):
    add("sensitivity_"+name,ref,title+" · сверка чувствительности",
        "ΔV / 0,0001 при сдвиге ставки на 1 б.п." if bp else "ΔV / 0,01 при относительном росте фактора на 1%",
        VALUES,PRICES,revaluation(D(".0001" if bp else ".01")))

for suffix,side,sign in (("up","вверх",1),("down","вниз",-1)):
    add("cvr_"+suffix,"MAR21.5","Кривизна при шоке "+side,
        "−Σ(V после − V до "+("−" if sign>0 else "+")+" RW × δ)",
        "value_base value_shocked delta risk_weight prices_verified",
        "Три согласованных ряда по инструментам. Вес положительный. Цены независимой переоценки подтверждены.",
        curvature_change(sign))
    add("curvature_"+suffix,"MAR21.5","Кривизна внутри корзины · шок "+side,
        "√max(0, Σ max(CVR,0)² + Σ ρᵢⱼ CVRᵢ CVRⱼ ψᵢⱼ)",
        "curvature correlations correlations_verified",MATRIX+" Пары двух отрицательных значений исключаются.",
        curvature_bucket)

for code,ref,title in (("delta_bucket","MAR21.4","Дельта или вега"),("crypto_bucket","SCO60.77","Криптоактивы группы 2a")):
    add(code,ref,title+" · агрегация внутри корзины","√max(0, Σ WS² + Σ ρᵢⱼ WSᵢ WSⱼ)",
        "weighted_sensitivities correlations correlations_verified",MATRIX,bucket)

add("cva_bucket","MAR50.53","CVA внутри корзины","√(Σ WS² + Σ ρᵢⱼ WSᵢ WSⱼ + 0,01 × Σ WS_hedge²)",
    "weighted_sensitivities weighted_hedges correlations correlations_verified",MATRIX,cva_bucket)
add("cva_portfolio","MAR50.53","CVA по корзинам","m_CVA × √(Σ K² + Σ γᵢⱼ Sᵢ Sⱼ)",
    BUCKETS+" m_cva multiplier_approved",MATRIX+" Суммы до ограничения ±K. Множитель 1, увеличение по решению надзора.",
    portfolios("cva"))
add("delta_portfolio","MAR21.4","Дельта или вега по корзинам","√(Σ K² + Σ γᵢⱼ Sᵢ Sⱼ)",
    BUCKETS,MATRIX+" При отрицательном подкоренном выражении пересчёт с ограничением исходных сумм до ±K.",
    portfolios("delta"))
add("curvature_portfolio","MAR21.5","Кривизна по корзинам","√max(0, Σ K² + Σ γᵢⱼ Sᵢ Sⱼ ψᵢⱼ)",
    BUCKETS,MATRIX+" Передайте суммы по выбранным направлениям шока.",portfolios("curvature"))
add("curvature_choice","MAR21.5","Выбор направления шока кривизны",
    "K↑ > K↓ либо при равенстве Σ CVR↑ > Σ CVR↓","k_up k_down cvr_up cvr_down",
    SERIES+" Введите 1 для направления вверх, 0 для направления вниз.",curvature_selection)
add("effective_maturity","CRE53.20","Эффективный срок неттинга по IMM",
    "min(5, 1 + Σ после года EE × Δt × df / Σ до года EffectiveEE × Δt × df)",
    "longest_original_years alternate_duration times_years expected_exposure discounts",
    SERIES+" Время в годах от даты расчёта с узлом 1. Положительные дисконт-факторы. Без замены кредитной дюрацией.",
    maturity)
add("sft_floor","CRE56.11","Применение минимального дисконта к неттингу SFT",
    "(Σ заимствовано − Σ предоставлено) / Σ предоставлено ≥ портфельный минимум",
    "lent lent_floors borrowed borrowed_floors",
    "Суммы нетто и соответствующие минимальные дисконты в долях по каждой стороне. 1 при выполнении условия, иначе 0.",
    sft_floor)
add("es_horizons","MAR33.4","Ожидаемые потери с поправкой на горизонт ликвидности",
    "√(ES₁₀² + ES₂₀² + 2 ES₄₀² + 2 ES₆₀² + 6 ES₁₂₀²)",
    "es_portfolio es_subsets nested_sets",
    "Все ES рассчитаны на 10 днях. Ряд из четырёх вложенных подмножеств для горизонтов 20, 40, 60 и 120 дней.",
    expected_shortfall)
add("spearman","MAR32.38","Корреляция Спирмена по HPL и RTPL","cov(R_HPL, R_RTPL) / (σ_HPL × σ_RTPL)",
    "hpl rtpl same_trading_days",PNL+" При совпадающих значениях нужна согласованная обработка рангов.",rank_correlation)
add("ks","MAR32.41","Статистика Колмогорова–Смирнова","max |F_HPL − F_RTPL|",
    "hpl rtpl same_trading_days",PNL,distribution)
add("pla_weight","MAR33.45","Вес промежуточной зоны в надбавке PLA","0,5 × Σ SA(промежуточная) / Σ SA(зелёная и промежуточная)",
    "sa_charges pla_zones desk_approved",SERIES+" По торговым столам. Зоны 0 зелёная, 1 промежуточная, 2 красная. "
    "Включаются только одобренные столы.",surcharge_factor)
add("parallel_shock","SRP31.91","Параллельный процентный шок","± величина шока",
    "magnitude_bp direction","Базисные пункты. Направление 1 или −1.",interest_shock("parallel"))
add("short_shock","SRP31.91","Краткосрочный процентный шок","± величина × exp(−t/x)",
    SHAPE,SHOCK,interest_shock("short"))
add("long_shock","SRP31.91","Долгосрочный компонент поворота кривой","± величина × (1 − exp(−t/x))",
    SHAPE,SHOCK+" Только компонент поворота кривой.",interest_shock("long"))
add("eve_losses","SRP31.129","Максимальная потеря EVE по валютам","max из шести сумм положительных ΔEVE",
    SCENARIOS+" material_currencies default_aggregation",SERIES+" Шесть рядов по всем существенным валютам. "
    "Суммы уже в одной валюте. Без национальной замены порядка агрегации.",eve_losses)
add("shock_percentile","SRP98.60","Калибровка шока по историческим изменениям","Квантиль 99,9% абсолютных изменений",
    "first_part second_part observation_count interpolation calibration_confirmed",
    "Две последовательные части полного ряда после SRP98.57–59 за 2000–2023. Подтвердите полноту календаря, "
    "окно 125 дней и способ интерполяции nearest_rank или linear. Это воспроизведение калибровки.",percentile)

for code,formula in (("ulf","B + ULF × (L − B)"),("lf","LF × L"),("bf","BF × B"),("auf","B + AUF × L")):
    add("ead_"+code,"CRE36.95","Сверка оценки EAD по методу "+code.upper(),formula,
        "balance credit_limit factor"+(" stable_region" if code=="ulf" else ""),
        "Метод оценки выбирает банк. Коэффициент в долях. Для ULF подтвердите отсутствие нестабильности оценки.",ead(code))

for name,operand in (("cc1","cc1_r60_a"),("ov1","ov1_r29_a")):
    add("km_"+name,"DIS20.2","Сверка RWA между KM1 и "+name.upper(),
        "KM1 4/a = "+("CC1 60/a" if name=="cc1" else "OV1 29/a"),operand,
        "reported — строка 4/a KM1 в том же периметре и на ту же дату.",lambda r,f=operand: nonnegative(r[f]))
add("ov_cr6","DIS20.5","Сверка кредитного риска между OV1 и CR6","OV1 3/a = Σ итогов CR6 − OV1 5/a",
    "cr6_totals ov1_r5_a same_scope","Все сопоставимые портфели из CR6 в одном массиве. reported — OV1 3/a.",cro)
add("cr4_cr5","DIS40.2","Сверка экспозиций между CR4 и CR5","CR4 12/c = CR5 11/d после конвертации − CR4 12/d",
    "cr5_converted_r11_d cr4_r12_d same_scope","Подтвердите сопоставимость конвертации и периметра. reported — CR4 12/c.",cr4)
add("stable_rate","LCR40.7","Отток по стабильным розничным депозитам","ставка ≥ 5% или ≥ 3% при выполнении LCR40.11–12",
    "fully_insured relationship_or_transactional reduced_rate_confirmed",
    "В процентах. Для пониженной ставки нужны решение юрисдикции и подтверждение дополнительных условий.",stable_rate,">=")
add("unstable_rate","LCR40.13","Отток по менее стабильным розничным депозитам","ставка ≥ 10%",
    "national_rate_pct","Минимум с учётом заданной ставки надзора в процентах.",lambda r: max(D(10),nonnegative(r["national_rate_pct"])),">=")
add("fallback_rw","RBC20.6","Резервный риск-вес секьюритизации","RW = 1250%",
    "sec_irba sec_erba sec_iaa sec_sa","По каждому подходу укажите доступность 0 или 1. Только при отсутствии всех четырёх. "
    "reported в процентах.",fallback_rw)
add("ilm_direction","OPE25.9","Направление изменения ILM","sign(ILM − 1) = sign(LC − BIC)",
    "loss_component bic loss_formula_used","Укажите знак полученного ILM относительно 1 как −1, 0 или 1. "
    "Исключите случаи фиксированного ILM.",ilm_direction)
add("short_default","OPE25.10","Операционный риск по умолчанию при короткой истории","ORC = BIC",
    "years_available supervisory_exception short_history_confirmed bic",
    "Менее 5 лет качественных данных без надзорного исключения. EUR, billions. Отдельно проверьте OPE25.13.",
    default_orc,start="2027-01-01")
add("fixed_ilm","OPE25.11","Фиксированный ILM по решению надзора","ILM = 1",
    "fixed_by_supervisor","Нужно действующее национальное решение. Сохраняются требования о раскрытии.",fixed_ilm)
