"""Render the published application-level comparison as HTML or a wiki section."""

import argparse
from html import escape
import json
from pathlib import Path
import sys

PIPE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPE))
from outcomes import SOLVED_HEADING, solved_comparison
from timing import HEADING, speedup

TITLE = "Что дают настройки cvc5 и Z3, выбранные разработчиками приложений"
COLUMNS = [
    "Приложение",
    "SMT-solver",
    "Сессий",
    SOLVED_HEADING,
    HEADING,
    "Какие настройки меняли",
]
PIPELINE = "https://github.com/ksmt-ml/ksmt-ml/tree/experiments/shipped-vs-default/research/solver-defaults"
RELEASE = "https://github.com/ksmt-ml/ksmt-ml/releases/tag/solver-settings-v2"


def report(summary, wiki=False):
    settings = json.loads(Path(__file__).with_name("settings.json").read_bytes())
    totals = {
        k: sum(r[k] for r in summary.values())
        for k in ("sessions", "checks", "comparable", "conflicts")
    }
    text = (
        f"На Intel Core i7-1260P под Linux мы сравнили настройки разработчиков со стандартными "
        f"на {totals['sessions']} сессиях с несколькими запросами, "
        "измеряя ускорение только при совпадении ответов во всех повторах."
    )
    table = []
    order = sorted(
        summary,
        key=lambda a: (
            a != "Kind 2",
            summary[a]["ratio"] is None,
            summary[a]["ratio"] or 1,
            a,
        ),
    )
    for app in order:
        r = summary[app]
        cells = [
            "F★" if app == "FStar" else app,
            r["engine"],
            str(r["sessions"]),
        ]
        delta = r["shipped"] - r["default"]
        if wiki:
            change = (
                f"$\\color{{{'green' if delta>0 else 'red'}}}{{{delta:+d}}}$"
                if delta
                else "0"
            )
            value = f"{1/r['ratio']:.2f}" if r["ratio"] is not None else None
            factor = (
                "—"
                if value is None
                else (
                    "×1.00"
                    if value == "1.00"
                    else f"$\\color{{{'green' if r['ratio']<1 else 'red'}}}{{\\times {value}}}$"
                )
            )
        else:
            change = solved_comparison(r["shipped"], r["default"])
            factor = speedup(r["ratio"])
        options = "<br>".join(escape(entry) for entry in settings[app])
        table.append(cells + [change, factor, options])
    if wiki:
        lines = [
            "## " + TITLE,
            "",
            text,
            "",
            "| " + " | ".join(COLUMNS) + " |",
            "| --- | --- | ---: | ---: | ---: | --- |",
        ]
        return (
            "\n".join(lines + ["| " + " | ".join(cells) + " |" for cells in table])
            + f"\n\n[Пайплайн эксперимента]({PIPELINE}) · [Скачать датасет]({RELEASE})\n"
        )
    headers = "".join('<th scope="col">' + escape(c) + "</th>" for c in COLUMNS)
    rows = "".join(
        "<tr>" + "".join("<td>" + c + "</td>" for c in cells) + "</tr>"
        for cells in table
    )
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{TITLE}</title><style>body{{max-width:920px;margin:3rem auto;padding:0 1rem;font:17px/1.5 system-ui;color:#172734}}table{{border-collapse:collapse;width:100%}}td,th{{padding:8px;text-align:left;border-bottom:1px solid #ccd4d5}}.gain,.faster{{color:#176832}}.loss,.slower{{color:#a12729}}</style>
<h1>{TITLE}</h1><p>{text}</p>
<table><thead><tr>{headers}</tr></thead><tbody>{rows}</tbody></table>
<p><a href="{PIPELINE}">Пайплайн эксперимента</a> · <a href="{RELEASE}">Скачать датасет</a></p>
<p>Сессия полностью решена, если все запросы во всех повторах завершились ответом SAT или UNSAT. Разница показывает, на сколько больше или меньше таких сессий дали настройки разработчиков. Ускорение равно времени по умолчанию, делённому на время с настройками разработчиков. Каждому исходному примеру в оценке времени дали одинаковый вес.</p>
<p>Из {totals['sessions']} сессий в сравнение времени вошли {totals['comparable']}. Число запросов в объединённой выборке — {totals['checks']}. Запросов, получивших и SAT, и UNSAT, — {totals['conflicts']}. Выборка состоит из примеров и тестов проектов, которые удалось воспроизвести с настройками приложения.</p>
</html>"""


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("summary", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--wiki-section", action="store_true")
    args = p.parse_args()
    args.output.write_text(
        report(json.loads(args.summary.read_bytes()), args.wiki_section),
        encoding="utf-8",
    )
