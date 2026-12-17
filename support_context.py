"""Контекст для сводки поддержки из снимка учебной выгрузки."""

import argparse
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

WINDOW_DAYS = 30
MIN_USERS = 5
KINDS = ("проблема", "пожелание")
TOPIC_FIELDS = ("kind", "action", "stage", "detail")
SOURCE_FIELDS = ("text", "screen")
DEFAULT_DATA = Path(__file__).parent / "data" / "tickets.jsonl"


def clean(value):
    """Регистр, лишние пробелы и ё не меняют значение справочного поля."""
    return " ".join(value.casefold().replace("ё", "е").split())


def filled(value):
    return isinstance(value, str) and bool(value.strip())


def calendar_day(value):
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("ожидается дата ГГГГ-ММ-ДД")
    result = date.fromisoformat(value)
    if result.isoformat() != value:
        raise ValueError("ожидается дата ГГГГ-ММ-ДД")
    return result


def read_jsonl(path):
    with Path(path).open(encoding="utf-8") as file:
        for line_no, line in enumerate(file, start=1):
            if line.strip():
                try:
                    yield json.loads(line)
                except json.JSONDecodeError as error:
                    raise ValueError(f"{path}, строка {line_no}: {error.msg}") from error


def review_reason(ticket):
    """Проверка результата извлечения. Сомнительные строки видит только аналитик."""
    if ticket.get("conflict", False) is not False:
        return "conflict"
    if not filled(ticket.get("user")):
        return "missing_user"
    facts = ticket.get("facts")
    if not isinstance(facts, dict) or not all(filled(facts.get(k)) for k in TOPIC_FIELDS):
        return "missing_facts"
    if clean(facts["kind"]) not in KINDS:
        return "unknown_kind"
    field, quote = facts.get("source"), facts.get("quote")
    if field not in SOURCE_FIELDS or not filled(ticket.get(field)):
        return "missing_source"
    if not filled(quote) or quote not in ticket[field]:
        return "unverified_quote"
    return None


def load_snapshot(db, tickets):
    """Номер уникален во всей выгрузке. Последняя запись заменяет предыдущую целиком."""
    db.execute("""CREATE TABLE tickets (
        id INTEGER PRIMARY KEY, registered TEXT NOT NULL, product TEXT NOT NULL,
        payload TEXT NOT NULL
    )""")
    for number, ticket in enumerate(tickets, start=1):
        if not isinstance(ticket, dict) or type(ticket.get("id")) is not int or ticket["id"] < 1:
            raise ValueError(f"запись {number}: нужен положительный целый id")
        if not filled(ticket.get("product")):
            raise ValueError(f"запись {number}: нужен продукт")
        try:
            registered = calendar_day(ticket.get("date"))
        except ValueError as error:
            raise ValueError(f"запись {number}: неверная дата регистрации") from error
        db.execute(
            "INSERT OR REPLACE INTO tickets VALUES (?, ?, ?, ?)",
            (
                ticket["id"],
                registered.isoformat(),
                clean(ticket["product"]),
                json.dumps(ticket, ensure_ascii=False),
            ),
        )
    db.execute("CREATE INDEX period ON tickets(product, registered)")


def examples(group):
    """Сначала первоисточник со скриншота, затем текст другого пользователя."""
    first = next((t for t in group if t["facts"]["source"] == "screen"), group[0])
    others = [t for t in group if t["user"].strip() != first["user"].strip()]
    if not others:
        return [first]
    second = next((t for t in others if t["facts"]["source"] == "text"), others[0])
    return [first, second]


def assemble(db, product, as_of, kind=None):
    """Вернуть пару из контекста для модели и локального журнала аналитика."""
    end = calendar_day(as_of)
    if end.toordinal() < WINDOW_DAYS:
        raise ValueError("нужны 30 календарных дней до конца периода включительно")
    start = end - timedelta(days=WINDOW_DAYS - 1)
    if kind is not None and kind not in KINDS:
        raise ValueError("неизвестный тип обращения")
    audit = {"review": [], "groups": [], "sources": {}}
    context = {"start": start.isoformat(), "end": end.isoformat(), "kind": kind, "topics": []}
    if (
        not filled(product)
        or not db.execute(
            "SELECT 1 FROM tickets WHERE product = ? LIMIT 1", (clean(product),)
        ).fetchone()
    ):
        context.update(status="clarify", question="Уточните точное название продукта.")
        return context, audit

    context["product"] = clean(product)
    rows = db.execute(
        """SELECT payload FROM tickets
           WHERE product = ? AND registered BETWEEN ? AND ?
           ORDER BY registered, id""",
        (clean(product), context["start"], context["end"]),
    )
    groups = defaultdict(list)
    for (payload,) in rows:
        ticket = json.loads(payload)
        reason = review_reason(ticket)
        if reason:
            audit["review"].append({"id": ticket["id"], "reason": reason})
            continue
        key = tuple(clean(ticket["facts"][k]) for k in TOPIC_FIELDS)
        if kind is None or key[0] == kind:
            groups[key].append(ticket)

    def ranking(item):
        key, members = item
        users = {t["user"].strip() for t in members}
        return -len(users), -len(members), key

    for _, members in sorted(groups.items(), key=ranking):
        # Ключ допускает е вместо ё. В выдаче сохраняем написание из первой записи.
        first = members[0]["facts"]
        card = {k: " ".join(first[k].casefold().split()) for k in TOPIC_FIELDS}
        card["users"] = len({t["user"].strip() for t in members})
        card["tickets"] = len(members)
        audit["groups"].append({**card, "ids": [t["id"] for t in members]})
        if card["users"] < MIN_USERS:
            continue
        card["evidence"] = []
        for ticket in examples(members):
            ref = f"E{len(audit['sources']) + 1}"
            facts = ticket["facts"]
            audit["sources"][ref] = ticket["id"]
            card["evidence"].append(
                {"ref": ref, "source": facts["source"], "quote": facts["quote"]}
            )
        context["topics"].append(card)

    if context["topics"]:
        context["status"] = "ok"
    elif audit["groups"] or audit["review"]:
        context["status"] = "no_topics"
    else:
        context["status"] = "no_data"
    return context, audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--product", help="точное название продукта")
    parser.add_argument("--as-of", required=True, help="последний день периода ГГГГ-ММ-ДД")
    parser.add_argument("--kind", choices=KINDS)
    parser.add_argument(
        "--audit", action="store_true", help="добавить локальную сверку с номерами заявок"
    )
    args = parser.parse_args()
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            load_snapshot(db, read_jsonl(args.data))
            context, audit = assemble(db, args.product, args.as_of, args.kind)
    except (ValueError, OSError, OverflowError) as error:
        parser.error(str(error))
    output = {"context": context, "audit": audit} if args.audit else context
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
