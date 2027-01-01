"""Explain coverage at expression level. Conditions may have a shared implementation.

The catalogue is the reviewed December evidence. Dates, fields and source revisions for a
specific run are resolved separately by regulatory_monitor.plan, never by these exports.
"""
from collections import Counter, defaultdict
from functools import lru_cache

from . import basel_edition as edition, basel_catalogue, basel_monitor as bm, regulatory_monitor as monitor

MAPPED = {
    "SCO60-002":"sensitivity_crypto", "SCO60-004":"crypto_bucket",
    "CRE53-004":"effective_maturity", "CRE56-003":"sft_floor",
    "MAR21-003":"delta_bucket", "MAR21-012":"delta_portfolio",
    "MAR21-024":"cvr_up", "MAR21-025":"cvr_down",
    "MAR21-030":"curvature_choice", "MAR21-031":"curvature_choice",
    "MAR21-032":"curvature_choice", "MAR21-033":"curvature_choice",
    "MAR21-045":"curvature_portfolio","MAR21-058":"sensitivity_rate",
    "MAR21-059":"sensitivity_spread","MAR21-060":"sensitivity_equity",
    "MAR21-062":"sensitivity_repo","MAR21-063":"sensitivity_commodity","MAR21-064":"sensitivity_fx",
    "MAR32-007":"spearman", "MAR33-001":"es_horizons",
    "MAR33-011":"pla_weight", "MAR33-012":"pla_weight",
    "MAR50-032":"cva_bucket","MAR50-033":"cva_portfolio",
    "SRP31-002":"parallel_shock","SRP31-004":"short_shock","SRP31-006":"long_shock",
    "SRP31-033":"eve_losses","SRP98-012":"shock_percentile",
    "CRE36-B00201":"ead_ulf", "CRE36-B00201.2":"ead_lf",
    "CRE36-B00201.3":"ead_bf", "CRE36-B00201.4":"ead_auf",
    "DIS20-B00076":"km_cc1 km_ov1", "DIS20-B00201":"ov_cr6", "DIS40-B00180":"cr4_cr5",
    "LCR40-B00011":"stable_rate", "LCR40-B00029":"unstable_rate",
    "MAR32-B00089":"zone","MAR32-B00090":"zone",
    "OPE25-B00016":"OPE25-B00013-1","OPE25-B00017":"OPE25-B00013-1","OPE25-B00018":"OPE25-B00013-1",
    "OPE25-B00021":"ilm_direction","OPE25-B00022":"operational","OPE25-B00022.2":"short_default",
    "OPE25-B00024.2":"fixed_ilm","OPE25-B00027":"loss_min","DIS60-B00044":"fixed_ilm",
    "RBC20-B00033":"fallback_rw",
    **{f"RBC30-B{i:05d}":"conserve" for i in range(9,14)},
}
THRESHOLDS = {
    "LCR20-001":"LCR","NSF20-001":"NSFR","RBC20-B00003":"CET1",
    "RBC20-B00004":"TIER1","RBC20-B00005":"TOTAL_CAPITAL",
}
EXPLANATIONS = {
    "arithmetic":"Сверка числового результата по выбранной методике.",
    "scenario":"Сверка по специальной методике с проверкой дополнительных входных условий.",
    "threshold":"Сравнение готового процентного показателя с базовым ориентиром.",
    "condition":"Условие проверяется внутри расчёта или при выборе ветви методики.",
    "conflicting_sources":"В разных таблицах BIS указаны разные строки MR2. Согласуйте соответствие с надзором.",
    "post_transition_only":"Полное значение после перехода. Для 2026 и 2027 годов используйте график RBC90.",
    "reference_only":"Справочное p-значение на границе. Зону определяют коэффициент Спирмена и статистика KS.",
}
RELATED = {
    "SCO40.33":["submission"], "SCO40.34":["submission"], "SCO40.35":["submission"],
    "MAR32.35":["spearman","ks"],"MAR32.36":["spearman"],"MAR32.37":["spearman"],
    "MAR32.39":["ks"], "MAR32.40":["ks"],"MAR50.9":["RBC20-B00053-1"],
    "MAR50.41":["cva_portfolio"],"RBC90.2":["floor"],"RBC20.4":["floor"],
    "OPE25.7":["operational"],"OPE25.8":["operational"],"OPE25.9":["operational"],
    "OPE25.11":["operational"],"OPE25.12":["operational"],
    "LCR40.11":["stable_rate"],"LCR40.12":["stable_rate"],
    "OPE25.21":["loss_class"], "OPE25.24":["received_recovery"],"OPE25.32":["loss_exclusion"],
    "LCR30.31":["hqla_caps"],"LCR30.33":["hqla_caps"],"LCR30.34":["hqla_caps"],"LCR30.35":["hqla_caps"],
    "LEX10.8":["lex_report"],"RBC20.11":["floor_paths"],"RBC20.12":["floor_method"],
}


@lru_cache(maxsize=1)
def matrix():
    """Fail closed on a stale binding or a newly encountered unsupported expression."""
    cards,_,rows = bm.catalogue()
    by_code = {c["code"]:k for k,c in cards.items()}
    active = {k for k,c in monitor.definitions() if c["authority"]=="basel"}
    out = []
    for row in rows:
        ident,position,reason = row["id"],row["position"],row["reason"]
        keys = row["keys"]
        if not keys:
            if ident in ("MAR32-B00089","MAR32-B00090") and position==2:
                reason = "reference_only"
            elif ident in THRESHOLDS:
                keys = ["basel:basel:"+THRESHOLDS[ident]]
                reason = "threshold"
            elif ident=="MAR21-038":
                keys = [by_code[{1:"curvature_up",2:"curvature_down"}[position]]]
                reason = "scenario"
            elif ident in MAPPED:
                keys = [by_code[c] for c in MAPPED[ident].split()]
                reason = "condition" if reason=="branch_condition" else "scenario"
        if reason not in EXPLANATIONS or not set(keys)<=active or (reason=="conflicting_sources" and keys):
            raise ValueError(f"Unreviewed expression mapping {ident} / {position}")
        out.append(dict(row,reason=reason,keys=keys,explanation=EXPLANATIONS[reason]))
    return tuple(out)


def evidence():
    details = defaultdict(list)
    for row in matrix():
        details[row["id"]].append(row)
    for item in basel_catalogue.catalogue_records():
        yield {**{k:item[k] for k in ("id","kind","reference","page","last","ru","en","origin",
                                     "chapter","effective","url","review")},
               "expressions":details[item["id"]],"automatic":False}


def mapping():
    """Separate exact numbered references from other table, heading, or dependency links."""
    exact,other = defaultdict(set),defaultdict(set)
    by_code = {}
    for key,c in monitor.definitions():
        if c["authority"]!="basel":
            continue
        by_code[c["code"]] = key
        exact[c["clause"]].add(key)
        if c["kind"]=="basel_principle":
            other[c["intro"]].add(key)
            for criterion in c["criteria"]:
                exact[criterion["ref"]].add(key)
    for row in matrix():
        exact[row["ref"]].update(row["keys"])
    for ref,methods in RELATED.items():
        edition.locator(ref)
        other[ref].update(by_code[k] for k in methods)
    return exact,other


def statistics():
    rows=matrix()
    return dict(expressions=len(rows),with_method=sum(bool(r["keys"]) for r in rows),
                reasons=dict(sorted(Counter(r["reason"] for r in rows).items())),
                variants=sum(c["authority"]=="basel" for k,c in monitor.definitions()))


if __name__=="__main__":
    import json
    print(json.dumps(statistics(),sort_keys=True))
