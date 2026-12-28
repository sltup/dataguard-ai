"""Short bookkeeper-facing explanations and synthetic observations. No private records."""
import csv
from io import StringIO

from . import reporting_rules as rules

LABELS={
    "entity_id":"Организация или группа","item_id":"Объект или класс","period_start":"Начало периода",
    "date":"Дата отчёта","unit":"Единица измерения","currency":"Валюта","version":"Версия отчёта",
    "perimeter":"Периметр отчёта","reporting_standard":"Стандарт отчётности","measurement":"Условие применимости",
    "cost":"Себестоимость","nrv":"Чистая стоимость продажи","carrying_amount":"Балансовая стоимость",
    "reserve":"Остаток резерва","original_cost":"Первоначальная стоимость с изменениями",
    "gross_amount":"Валовая стоимость","accum_depreciation":"Накопленная амортизация без обесценения",
    "accum_impairment":"Накопленное обесценение","provision_opening":"Обязательство на начало",
    "provision_closing":"Обязательство на конец","recognised":"Признано и доначислено",
    "used":"Использовано без знака минус","released":"Восстановлено без знака минус",
    "interest":"Проценты за период","discount_effect":"Эффект времени и ставки со знаком",
    "other_changes":"Прочие раскрытые изменения со знаком","ppe_opening":"Стоимость на начало",
    "ppe_closing":"Стоимость на конец","additions":"Поступления","disposals":"Выбытия и переводы со знаком минус",
    "combinations":"Объединения бизнесов","revaluation_oci":"Переоценка и обесценение через прочий совокупный доход",
    "impairment_pl":"Убыток от обесценения со знаком минус","reversals_pl":"Восстановление обесценения",
    "depreciation_charge":"Начисленная амортизация со знаком минус","translation_fx":"Валютный пересчёт",
    "cash_opening":"Деньги и эквиваленты на начало","cash_closing":"Деньги и эквиваленты на конец",
    "operating_net":"Операционный поток","investing_net":"Инвестиционный поток","financing_net":"Финансовый поток",
    "fx_effect":"Курсовой эффект","position_cash":"Денежная статья в отчёте о финансовом положении",
    "other_equivalents":"Эквиваленты в других статьях","excluded_cash":"Исключённые из состава суммы",
    "qualifying_overdraft":"Включаемые овердрафты до востребования без знака минус",
    "recoverable":"Возмещаемая сумма","value_in_use":"Ценность использования",
    "fair_value_less_costs":"Справедливая стоимость за вычетом затрат на выбытие",
    "loss_bucket":"Категория кредитных потерь","allowance_opening":"Резерв на начало",
    "allowance_closing":"Резерв на конец","new_allowance":"Резерв по новым инструментам",
    "remeasurement":"Изменение оценки риска со знаком","transfers":"Чистый перенос между категориями",
    "written_off":"Списание за счёт резерва без знака минус",
}

STORIES={
    "rsbu.inventory":("Магазин уценил партию зимней обуви до ожидаемой цены продажи за вычетом расходов.",
                      "В баланс попала стоимость до вычета комиссии площадки."),
    "rsbu.inventory_reserve":("Склад пересмотрел резерв по уценённой партии в конце сезона распродаж.",
                              "В выгрузке сохранили остаток до последнего восстановления резерва."),
    "ifrs_ru.inventory":("Дистрибьютор консолидирует партию техники, цена продажи которой пока выше себестоимости.",
                         "Необоснованная надбавка завысила показатель запасов."),
    "rsbu.equipment":("Производитель обновил стоимость станка после модернизации и пересчитал амортизацию.",
                      "Часть накопленной амортизации потеряна при обновлении регистра."),
    "ifrs_ru.equipment":("Группа сводит показатели складской техники, которую учитывает по модели затрат.",
                         "Не вся сумма обесценения попала в отчёт дочерней компании."),
    "ifrs_ru.equipment_movement":("У группы изменился парк связи после покупки оператора и выбытия старого оборудования.",
                                  "Часть выбывшего оборудования осталась в конечном остатке класса."),
    "rsbu.provisions":("Завод признал обязательства по гарантии и списал расходы на уже выполненные ремонты.",
                       "Использование обязательства отражено в регистре, но не полностью уменьшило остаток."),
    "ifrs_ru.provisions":("Группа обновила оценку будущего демонтажа и ставку дисконтирования.",
                          "Часть эффекта дисконтирования попала в конечную сумму дважды."),
    "ifrs_ru.cash_flow":("Экспортёр привлёк финансирование, купил оборудование и пересчитал валютный счёт.",
                         "В итоговую сумму попал лишний результат валютного пересчёта."),
    "ifrs_ru.cash_composition":("У группы часть эквивалентов раскрыта отдельно, а овердрафт входит в управление деньгами.",
                                "Часть исключённых остатков повторно включена в итог отчёта о движении денег."),
    "ifrs_ru.recoverable":("Производитель оценил цех по будущим потокам и по возможной продаже за вычетом затрат.",
                           "В итог перенесли сумму до вычета части расходов на выбытие."),
    "ifrs_ru.loss_allowance":("По отдельному классу займов часть договоров перешла из двенадцатимесячной оценки в пожизненную.",
                              "Списание учли в регистре, но только частично вычли из остатка резерва."),
}


def scenario(key):
    item=rules.RULES[key]
    normal=rules.example(key)
    changed=rules.example(key,changed=True)
    column=item.fields[0]
    story,reason=STORIES[key]
    return dict(day=normal["date"],organization="commercial",story=story,reason=reason,
                unit="тыс. руб.",column=column,after=changed[column],normal=normal,
                labels={k:LABELS[k] for k in normal},expected="outside")


def demo_csv(key,day):
    """Only hard-coded synthetic fixtures, with a matching row and deliberately different totals."""
    if day not in rules.DAYS or key!="mixed" and key not in rules.RULES:
        raise ValueError("Такого примера или периода нет в каталоге.")
    groups=(("rsbu.inventory",(0,1)),("ifrs_ru.inventory",(0,4))) if key=="mixed" else ((key,(0,1,4)),)
    rows=[]
    for link,deltas in groups:
        target=rules.RULES[link].fields[0]
        for i,delta in enumerate(deltas,1):
            row=rules.example(link,day=day)
            row["entity_id"]=f"demo-{i}"
            row[target]=str(int(row[target])+delta)
            rows.append(row)
    output=StringIO(newline="")
    writer=csv.DictWriter(output,fieldnames=list(rows[0]),delimiter=";",lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return "\ufeff"+output.getvalue()
