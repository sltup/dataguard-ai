"""Shared vocabulary matching for bounded, source-independent schema profiling."""

import re
from collections import Counter


BASE_CURRENCY = "RUB"
CURRENCY_SUFFIXES = {
    "руб": BASE_CURRENCY, "рубли": BASE_CURRENCY, "рублях": BASE_CURRENCY, "рублей": BASE_CURRENCY,
    **{code.lower(): code for code in (BASE_CURRENCY, "USD", "EUR", "CNY", "GBP", "JPY", "KZT", "BYN", "CHF", "AED")},
}


def normalize(value):
    value = re.sub(r"(?<=[a-zа-яё0-9])(?=[A-ZА-ЯЁ])", "_", value.strip())
    return re.sub(r"[^\w]+", "_", value.casefold().replace("ё", "е")).strip("_")


def name_parts(name):
    token = normalize(name.rstrip().replace("₽", " руб ").replace("€", " eur "))
    base, _, suffix = token.rpartition("_")
    if base and suffix in CURRENCY_SUFFIXES:
        return base.removesuffix("_в").removesuffix("_in"), CURRENCY_SUFFIXES[suffix]
    return token, None


def bind_roles(columns, role_for, proposals=None):
    """Keep only unambiguous one-column bindings and give exact evidence priority."""
    proposed = proposals or {}
    detected = [role_for(name) for name, _ in columns]
    counts = Counter(role for role in detected if role is not None)
    guessed = Counter(proposed.values())
    roles = {role: index for index, role in enumerate(detected) if role is not None and counts[role] == 1}
    for index, (name, _) in enumerate(columns):
        role = proposed.get(name)
        if detected[index] is None and role is not None and not counts[role] and guessed[role] == 1:
            roles[role] = index
    return roles
