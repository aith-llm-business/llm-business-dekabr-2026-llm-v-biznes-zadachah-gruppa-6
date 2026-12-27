"""Offline replay of the validation rules, including the first 29 answers."""
from collections import Counter
from decimal import Decimal


from economics.run import HEADER, classify, context_for, schedule


def validate(rows, complete=True):
    expected = list(schedule())
    if not rows or len(rows) > len(expected) or (complete and len(rows) != len(expected)):
        raise ValueError(f"В журнале {len(rows)} из {len(expected)} записей")
    contexts = {}
    seen = set()
    for pos, (row, (rep, i, model, case)) in enumerate(zip(rows, expected), start=1):
        if (row["repeat"], row["case"], row["model"]) != (rep, i, model):
            raise ValueError(f"Неверная последовательность на строке {pos}")
        if row["utc"] in seen or row["count"] != 1 or row["seconds"] <= 0:
            raise ValueError(f"Повтор или пропуск на строке {pos}")
        seen.add(row["utc"])
        if i not in contexts:
            contexts[i] = context_for(case)
        verdict = classify(row, contexts[i])
        if verdict != row["status"] or row["valid"] != (verdict == "solved"):
            raise ValueError(f"Строка {pos}, повторная проверка дала {verdict}")
        if verdict in ("billing_error", "api_error"):
            raise ValueError(f"Неполный запуск {pos}, {verdict}")
        u = row["usage"]
        price = Decimal(row["billing"][HEADER])
        if u.get("cost") is not None and abs(Decimal(str(u["cost"]))-price) > Decimal("1e-8"):
            raise ValueError(f"Расхождение цены на строке {pos}")
        if u["prompt_tokens"] + u["completion_tokens"] != u["total_tokens"]:
            raise ValueError(f"Расхождение по токенам на строке {pos}")
        row.update(usd=float(price), input=u["prompt_tokens"], output=u["completion_tokens"])


def breakdown(batch):
    return dict(Counter(r["status"] for r in batch))


def example_text(row):
    head = row["billing"]
    parts = row["usage"].get("cost_details") or {}
    a = parts.get("upstream_inference_prompt_cost", head.get(HEADER+"-Input"))
    b = parts.get("upstream_inference_completions_cost", head.get(HEADER+"-Output"))
    prefix = (f"Пример № {row['case']}, повтор {row['repeat']}. Вход {row['input']} токенов, "
              f"выход {row['output']}. ")
    if a is not None and b is not None:
        return prefix + f"По детализации шлюза {float(a):.9f} + {float(b):.9f} = {row['usd']:.9f} USD."
    return prefix + f"Шлюз указал общую сумму {row['usd']:.9f} USD."
