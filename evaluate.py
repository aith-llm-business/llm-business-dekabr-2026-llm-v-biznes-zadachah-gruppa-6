"""Сравнение контекста с ручной разметкой и проверка воспроизводимости отчёта."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from support_context import DEFAULT_DATA, assemble, load_snapshot, read_jsonl

DATA = Path(__file__).parent / "evaluation"
REPORT = DATA / "results.md"


def expected_output(case, topics, evidence):
    """Разворачиваем эталон без доступа к выгрузке заявок и коду выборки."""
    end = date.fromisoformat(case["as_of"])
    context = {
        "start": (end - timedelta(days=29)).isoformat(),
        "end": case["as_of"],
        "kind": case["kind"],
        "status": case["status"],
        "topics": [],
    }
    if case["status"] == "clarify":
        context["question"] = "Уточните точное название продукта."
    else:
        context["product"] = case["product"].strip().lower().replace("ё", "е")

    refs, groups = {}, []
    for expected in case["topics"]:
        kind, action, stage, detail = topics[expected["topic"]]
        ids = expected["ids"]
        card = {
            "kind": kind,
            "action": action,
            "stage": stage,
            "detail": detail,
            "users": expected["users"],
            "tickets": len(ids),
        }
        groups.append({**card, "ids": ids})
        card["evidence"] = []
        for number in expected["examples"]:
            field, quote = evidence[str(number)]
            ref = f"E{len(refs) + 1}"
            refs[ref] = number
            card["evidence"].append({"ref": ref, "source": field, "quote": quote})
        context["topics"].append(card)
    return context, groups, refs, case["review"]


def actual_output(context, audit):
    published = [g for g in audit["groups"] if g["users"] >= 5]
    return context, published, audit["sources"], [r["id"] for r in audit["review"]]


def caption(result):
    context, _, _, review = result
    summary = ", ".join(f"{g['detail']} ({g['users']}/{g['tickets']})" for g in context["topics"])
    if review:
        summary = (summary + " / " if summary else "") + "разбор " + ", ".join(map(str, review))
    return (context["status"] + " " + summary).strip()


def evaluate():
    labels = json.loads((DATA / "topics.json").read_text(encoding="utf-8"))
    cases = list(read_jsonl(DATA / "cases.jsonl"))
    if not cases or len({c["name"] for c in cases}) != len(cases):
        raise ValueError("Нужны непустой набор и уникальные названия проверок")
    evidence = json.loads((DATA / "evidence.json").read_text(encoding="utf-8"))
    rows, failures, baseline_errors = [], [], []
    total_cards = total_quotes = 0
    with closing(sqlite3.connect(":memory:")) as db:
        load_snapshot(db, read_jsonl(DEFAULT_DATA))
        for index, case in enumerate(cases, start=1):
            context, audit = assemble(db, case["product"], case["as_of"], case["kind"])
            expected = expected_output(case, labels, evidence)
            actual = actual_output(context, audit)
            passed = expected == actual
            if not passed:
                failures.append((case["name"], expected, actual))
            total_cards += len(context["topics"])
            total_quotes += len(audit["sources"])
            # На тех же группах меняем только условие публикации.
            baseline = [g for g in audit["groups"] if g["tickets"] >= 5]
            if baseline != expected[1]:
                baseline_errors.append(index)
            mark = "✓" if passed else "ошибка"
            product = json.dumps(case["product"], ensure_ascii=False) if case["product"] else "∅"
            request = f"{product}, {case['as_of']}, {case['kind'] or 'оба типа'}"
            rows.append(
                f"| {index} | {case['name']} ({case['category']}) | {request} | "
                f"{caption(expected)} | {caption(actual)} | {mark} |"
            )
    size = len(cases)
    correct = size - len(failures)
    report = [
        "# Проверка сборки контекста",
        "",
        f"**Точное совпадение по запросам — {correct}/{size} ({correct / size:.1%}).** "
        f"В ответах {total_cards} карточек и {total_quotes} ссылок на примеры с учётом повторов между запросами.",
        "",
        "Успех требует совпадения всего контекста, состава и порядка заявок в опубликованных "
        "группах, локальных ссылок и списка ручного разбора. В таблице приведена краткая запись "
        "результата. В скобках указаны пользователи / обращения. Полные эталоны — "
        "[запросы](cases.jsonl), [темы](topics.json) и [цитаты](evidence.json).",
        "",
        f"Если применить порог к числу обращений, состав карточек расходится с эталоном "
        f"в {len(baseline_errors)} из {size} запросов "
        f"(№ {', '.join(map(str, baseline_errors)) or '—'}).",
        "",
        "| № | Сценарий | Запрос | Эталон | Факт | Итог |",
        "|---|---|---|---|---|---|",
        *rows,
    ]
    return "\n".join(report) + "\n", failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="обновить evaluation/results.md")
    args = parser.parse_args()
    report, failures = evaluate()
    print(report, end="")
    if failures:
        for name, expected, actual in failures:
            print(name, "ожидали", expected, "получили", actual, sep="\n")
        raise SystemExit(1)
    if args.write:
        REPORT.write_text(report, encoding="utf-8")
    elif report != REPORT.read_text(encoding="utf-8"):
        raise SystemExit(
            "Отчёт устарел. Проверьте изменения и выполните python3 evaluate.py --write"
        )


if __name__ == "__main__":
    main()
