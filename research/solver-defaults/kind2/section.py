"""Render the Kind 2 comparison for the Russian HTML report."""

from html import escape
from outcomes import SOLVED_HEADING, solved_comparison
from timing import HEADING, LEGEND, speedup


def number(value, digits=1):
    return f"{value:.{digits}f}".replace(".", ",")


def section(result, coverage):
    models = result["models"]
    runs_per_arm = result["runs"] // 2
    checks = result["checks"]
    repeats = runs_per_arm // result["sessions"]

    def solved(arm):
        counts = result["per_arm"][arm]
        total = counts.get("sat", 0) + counts.get("unsat", 0)
        return (
            number(total / repeats, 0)
            if total % repeats == 0
            else number(total / repeats)
        )

    rows = []
    for model, r in models.items():
        solved_sessions = coverage["models"][model]
        values = [escape(model), str(r["total"]), solved_comparison(solved_sessions["shipped"], solved_sessions["default"])]
        if r["comparable"]:
            values.extend(
                (
                    number(r["median_default_ms"]),
                    number(r["median_shipped_ms"]),
                    speedup(r["ratio"]),
                )
            )
        else:
            values.extend(("—", "—", "—"))
        rows.append("<tr>" + "".join("<td>" + v + "</td>" for v in values) + "</tr>")
    failures = sum(
        v.get("timeouts", 0) + v.get("errors", 0) for v in result["per_arm"].values()
    )
    changes = result["differences"]
    changed = " ".join(
        f"В {r['sessions']} сессиях на {r['positions']} позициях ответ {r['recorded'].upper()} из записи сменился на {r['observed'].upper()} при воспроизведении с "
        + (
            "параметрами по умолчанию."
            if r["arm"] == "default"
            else "параметрами приложения."
        )
        for r in changes
    )
    sufficient = [
        a
        for a in result["ablation"]
        if len(a["flags"]) == 1 and a.get("recovered", 0) == a["sessions"]
    ]
    tested = max((a["sessions"] for a in result["ablation"]), default=0)
    singles = ", ".join(
        "<code>" + escape(a["flags"][0]) + "</code>" for a in sufficient
    )
    ablation = (
        f"Каждый из следующих одиночных параметров восстановил все записанные ответы на этих сессиях: {singles}."
        if len(sufficient) > 1
        else (
            f"Один параметр <strong>{singles}</strong> восстановил все записанные ответы на этих сессиях."
            if singles
            else "Ни один одиночный параметр не восстановил все ответы."
        )
    )
    timed_out = sum(a["timeouts"] for a in result["ablation"])
    ratio = result["ratio"]
    timing = (
        "Для сравнения времени не нашлось сессий с совпавшими ответами."
        if ratio is None
        else f"Время сравнили только там, где при каждом повторе обе конфигурации дали один и тот же ответ на каждый запрос. Таких сессий — {result['comparable']} из {result['sessions']}. В этой группе cvc5 с настройками Kind 2 работал в среднем на <strong>{number(abs(ratio-1)*100)}% {'дольше' if ratio>=1 else 'быстрее'}</strong>."
    )
    totals = coverage["total"]
    return f"""<h2>Kind 2 и cvc5</h2>
<p>В выборке из {result['sessions']} сессий разница в числе полностью решённых сессий при переходе со стандартных настроек на настройки Kind 2 составила {solved_comparison(totals['shipped'], totals['default'])}.</p>
<p>На моделях Kind 2 параметры разработчиков позволили cvc5 решить в среднем <strong>{solved('shipped')} из {checks} запросов</strong> за повтор, стандартные параметры — <strong>{solved('default')} из {checks}</strong>. {timing}</p>
<p>Взяли {result['attempted']} примеров и регрессионных тестов из Kind 2 v3.0.0. На {len(models)} моделях записали {result['sessions']} разных сессий с двумя и более запросами и проверили, что cvc5 1.4.2 воспроизводит исходные ответы. Для каждой записи шесть раз запускали пару процессов на одном ядре, чередуя порядок. Для записи каждой модели отвели 15 с, для воспроизведения каждой сессии — 10 с. В обоих вариантах совпадали команды и их порядок, версия cvc5, необходимые функции и лимиты. Вариант Kind 2 включал <code>--ext-rew-prep=use</code>, <code>--mbqi</code>, <code>--full-saturate-quant</code>, а для части сессий с битовыми векторами также <code>--bitblast=eager</code>. Во втором варианте cvc5 использовал свои стандартные значения.</p>
<p>{changed} Ответ UNKNOWN означает, что решатель закончил проверку запроса без вывода SAT или UNSAT. Он может вернуть UNKNOWN задолго до лимита времени. Всего выполнено {result['runs']} запусков, с ошибкой или тайм-аутом — {failures}. Дополнительно на {tested} сессиях с изменившимися ответами проверили все подмножества переданных параметров по три раза. {ablation} В этом дополнительном опыте число запусков, достигших лимита в 10 с, — {timed_out}.</p>
<details><summary>Время cvc5 по моделям (число сессий в сравнении — {result['comparable']})</summary>
<p>{LEGEND}</p>
<table><thead><tr><th>Модель</th><th>Всего сессий</th><th>{SOLVED_HEADING}</th><th>По умолчанию, мс</th><th>Kind 2, мс</th><th>{HEADING}</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
<p>Миллисекунды — медианы по сессиям после взятия медианы по повторам. Коэффициент получен из парных отношений времени: медиана внутри сессии, затем среднее геометрическое по сессиям модели. В общей оценке все модели имеют одинаковый вес.</p></details>
<p>Измерение включает запуск процесса и загрузку команд. Большинство сессий занимают миллисекунды. Для оценки времени полного анализа Kind 2 и поведения на промышленных моделях нужны отдельные измерения. В набор для тюнера вошли только сессии, где приложение действительно изменяло параметры поиска. При оценке тюнера сперва сравниваем решённые запросы и тайм-ауты, затем время при совпадающих ответах.</p>
<p><a href="https://github.com/ksmt-ml/ksmt-ml/releases/tag/kind2-cvc5-v1">Данные Kind 2 для тюнера и эталонные измерения</a></p>"""
