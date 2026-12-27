"""Recalculate the report offline from the run log."""
import argparse
import math
from collections import Counter
from pathlib import Path

from economics.run import HERE, MODELS, read_jsonl
from economics.metrics import validate, breakdown, example_text

LOCAL = "openai/gpt-oss-20b"
HOURS, PEAK, AVAIL = 22*8, 3, 0.85
POWER_PRICE, IDLE, BUSY = 0.15, 0.1, 0.8
FIXED = 11499.99/36 + 30 + 50 + HOURS*IDLE*POWER_PRICE
API_FIXED = 0.0


def quantile(values, q):
    v = sorted(values)
    pos = (len(v)-1)*q
    a = int(pos)
    return v[a] + (v[math.ceil(pos)]-v[a])*(pos-a)


def server(rows):
    solved = sum(r["status"] == "solved" for r in rows)
    calls = rows
    if not solved or not calls or any(c["usd"] is None for c in calls):
        return None
    if max(c["input"]+c["output"] for c in calls) > 8192:
        return None
    seconds = (0.05*len(rows) + sum(0.1+c["input"]/4000+c["output"]/150
                                     for c in calls))/solved
    capacity = math.floor(HOURS*3600*AVAIL/PEAK/seconds)
    return seconds, capacity, seconds/3600*(BUSY-IDLE)*POWER_PRICE


def plot(path, rates, local, demand):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    _, cap, slope = local
    fig, ax = plt.subplots(figsize=(11.5, 6.7), layout="constrained")
    xmax = max(demand, cap)*1.25
    xs = [10*(xmax/10)**(j/500) for j in range(501)]
    palette = ["#1565ae","#ca5709","#008061","#7134a1"]
    for ix,(name, price) in enumerate(rates.items()):
        ax.plot(xs, [API_FIXED+price*x for x in xs], lw=2.4,
                color=palette[ix], ls="--" if ix==3 else "-",
                label=f"{name.split('/')[-1]}   ·   ${price*demand:.4f}")
        if price > slope:
            cross = (FIXED-API_FIXED)/(price-slope)
            if 10 <= cross <= cap:
                ax.scatter(cross, FIXED+slope*cross, label=f"Пересечение {name}: {cross:.1f}")
    ax.plot([10,cap], [FIXED+10*slope,FIXED+slope*cap], lw=3, color="#193343",
            label=f"Сервер RTX 5090   ·   ${FIXED+slope*demand:.2f}")
    ax.axvline(cap, ls="--", color="#6c7f87", label=f"Предел сервера   ·   {cap:,}".replace(",", " "))
    ax.axvline(demand, ls=":", color="#1f323d", label=f"План   ·   {demand}")
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlim(10, xmax)
    ax.set_ylim(0.0001, max(950, FIXED+cap*slope, xmax*max(rates.values())*1.1))
    ax.set_xticks([x for x in [10,100,1000,10000,100000] if x<=xmax],
                  [f"{x:,}".replace(","," ") for x in [10,100,1000,10000,100000] if x<=xmax])
    ax.set_yticks([.0001,.001,.01,.1,1,10,100,400],
                  ["0,0001","0,001","0,01","0,1","1","10","100","400"])
    ax.set_xlabel("Решённых задач в месяц   ·   обе шкалы логарифмические",labelpad=10)
    ax.set_ylabel("Месячный бюджет, USD",labelpad=12)
    ax.set_title("Стоимость решений через Disputa и на собственном сервере",
                 loc="left",pad=16,fontsize=15,weight="bold",color="#193343")
    if all(FIXED + slope*cap > API_FIXED + price*cap for price in rates.values()):
        ax.text(.025, .86, "В пределах мощности сервера все четыре API дешевле", transform=ax.transAxes,
                color="#193343", fontsize=11, weight="bold")
    ax.grid(alpha=.22)
    ax.spines[["top","right"]].set_visible(False)
    ax.legend(loc="lower right", title=f"При {demand} решениях в месяц",
              framealpha=.97, borderpad=1, labelspacing=.6)
    fig.savefig(path, dpi=145)
    plt.close(fig)


def build(rows, folder, demand):
    validate(rows)
    lines = ["# Расходы и время ожидания", "", f"План — {demand} входящих запросов в месяц. В первой таблице для сравнения заложено {demand} успешных решений. Все суммы в USD.",
             "", "| Disputa | Запуски | Решено | Набор | За решение | Месяц | Полная за решение |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    details, rates, waits = [], {}, {}
    batches = {m: [r for r in rows if r["model"] == m] for m in MODELS}
    for model, batch in batches.items():
        n = len(batch)
        ok = sum(r["status"] == "solved" for r in batch)
        known = sum(r["usd"] or 0 for r in batch)
        gaps = [r["case"] for r in batch if r["usd"] is None]
        price = f"≥ {known:.9f}" if gaps else f"{known:.9f}"
        summary = "н/д | н/д | н/д"
        if ok and not gaps:
            rates[model] = known/ok
            budget = demand*rates[model]+API_FIXED
            summary = f"{rates[model]:.8f} | {budget:.5f} | {budget/demand:.8f}"
        lines.append(f"| {model} | {n} | {ok} | {price} | {summary} |")
        errors = breakdown(batch)
        assumed = sum("cached_tokens" not in (r["usage"].get("prompt_tokens_details") or {}) for r in batch)
        providers = Counter(r.get("upstream") or "не указан" for r in batch)
        details.extend(["", f"## {model}", "",
                        "Маршруты Disputa — " + ", ".join(f"{k} ({v})" for k,v in providers.items()) + ".",
                        "", "Результаты — " + ", ".join(f"{k} ({v})" for k,v in errors.items()) + ".",
                        f"Без разбивки кэша — {assumed} вызовов. Пропущенных сумм нет.",
                        "", "| За запуск | n | p50 | p90 | p95 |", "|---|---:|---:|---:|---:|"])
        labels = dict(seconds="Время, с", input="Входные токены", output="Выходные токены", total="Всего токенов")
        for key in ("seconds", "input", "output", "total"):
            vals = []
            for r in batch:
                if key == "total":
                    if None not in (r["input"], r["output"]):
                        vals.append(r["input"]+r["output"])
                elif r[key] is not None:
                    vals.append(r[key])
            qs = [f"{quantile(vals,q):.3f}" if vals else "—" for q in (.5,.9,.95)]
            details.append(f"| {labels[key]} | {len(vals)} | " + " | ".join(qs)+" |")
            if key == "seconds":
                waits[model] = quantile(vals,.95)
        details.extend(["", example_text(batch[0])])
    lines += ["", f"Для {demand} входящих запросов без замены неудач бюджет составит", "", "| Модель | USD в месяц | Ожидается решений |", "|---|---:|---:|"]
    for m, batch in batches.items():
        avg = sum(r["usd"] for r in batch) / len(batch)
        success = sum(r["valid"] for r in batch) / len(batch)
        lines.append(f"| {m} | {demand*avg+API_FIXED:.6f} | {demand*success:.1f} |")
    lines += ["", f"Всего {len(rows)} запусков, успешно {sum(r['valid'] for r in rows)}. Расходы без пробы {sum(r['usd'] for r in rows):.9f} USD."]
    lines.extend(details)
    local = server(batches[LOCAL])
    lines.extend(["", "## Сервер и пилот", ""])
    if local and len(rates) == len(MODELS):
        secs, cap, slope = local
        calls = batches[LOCAL]
        peak = max(c["input"]+c["output"] for c in calls)
        lines.append(f"{len(calls)} вызовов, максимум {peak} токенов за вызов. "
                     f"На решение {secs:.3f} с работы сервера. Мощность {cap} решений/мес. "
                     f"Стоимость = {FIXED:.4f} + {slope:.9f} × N USD.")
        lines.append(f"При плане — {FIXED+slope*demand:.4f} USD." if demand <= cap
                     else "Один сервер не справится с планом.")
        cheapest = min(rates, key=rates.get)
        for m in dict.fromkeys([LOCAL, cheapest, *rates]):
            delta = rates[m]-slope
            first = math.floor((FIXED-API_FIXED)/delta)+1 if delta > 0 else cap+1
            text = (f"сервер дешевле при {first}–{cap} решениях в месяц" if first <= cap
                    else "сервер не дешевле в пределах мощности")
            lines.append(f"\nСравнение с {m} — {text}.")
        eligible = [m for m in rates if waits[m] <= 15]
        accurate = [m for m in eligible if all(r["valid"] for r in batches[m])]

        pick = min(eligible, key=rates.get) if eligible else min(rates, key=waits.get)
        lines.append(f"\nСамый дешёвый API — {cheapest}. Если учитывать только p95 ≤ 15 с и цену, "
                     f"лидирует {pick}, p95 {waits[pick]:.2f} с." if eligible else
                     f"\nВсе модели превышают целевые 15 с. Быстрее по p95 — {pick}. Пилот требует доработки.")
        if accurate:
            pick = min(accurate, key=waits.get)
            lines.append(f"\nДля пилота выбираем {pick} через Disputa. Среди моделей, прошедших все проверки, у неё минимальное p95 ({waits[pick]:.2f} с). Это рекомендация после анализа эксперимента.")
        lines.append(f"\nНа пределе одного сервера его месячный бюджет составляет {FIXED+slope*cap:.2f} USD, у {LOCAL} через API — {rates[LOCAL]*cap:.2f} USD, у {cheapest} — {rates[cheapest]*cap:.2f} USD.")
        if demand <= cap and FIXED+slope*demand < API_FIXED+rates[pick]*demand:
            lines.append("Сервер дешевле при плане. До покупки проверить локальный p95 и успех на том же наборе.")
        else:
            lines.append("Пересмотреть расчёт при приближении к мощности одного сервера, изменении тарифов или росте p95 выше 15 секунд.")
        plot(folder/"budget.png", rates, local, demand)
        lines.append("\n![Бюджет](budget.png)")
    else:
        lines.append("Сравнение неполное. Проверьте пропуски usage, число решений и лимит 8192 токена. "
                     "Неизвестные затраты не приравнены к нулю.")
    (folder/"report.md").write_text("\n".join(lines)+"\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", type=Path, default=HERE/"runs.jsonl")
    parser.add_argument("--demand", type=int, default=220)
    args = parser.parse_args()
    if args.demand <= 0:
        parser.error("Нагрузка должна быть положительной")
    build(list(read_jsonl(args.log)), args.log.parent, args.demand)
