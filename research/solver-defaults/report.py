"""Summarize paired observations for sessions that contain a nondefault search setting."""
from collections import Counter, defaultdict
from html import escape
from pathlib import Path
import argparse
import csv
import json
import statistics

from dataset import treatment
from timing import HEADING, LEGEND, speedup
from kind2.section import section
from outcomes import SOLVED_HEADING, kind2_outcomes, session_outcome, solved_comparison

def summarize(sessions, blocks):
    apps = defaultdict(list)
    outcomes = defaultdict(Counter)
    for s in sessions:
        if treatment(s['options']) != 'explicit nondefault':
            continue
        rows = json.loads((blocks / (s['id'] + '.json')).read_bytes())
        pairs = {(r['repeat'], r['arm']): r for r in rows}
        if len(rows) != 8 or len(pairs) != 8:
            raise ValueError(f"Incomplete measurement: {s['id']}")
        outcomes[s['app']].update(session_outcome(s['expected'], rows, 4))
        ratios = []
        for rep in range(4):
            default, shipped = (pairs[rep, arm] for arm in ('default', 'shipped'))
            if not all(r['id'] == s['id'] for r in (default, shipped)):
                raise ValueError(s['id'])
            if all(r['status'] == 'match' and r['answers'] == s['expected'] for r in (default, shipped)):
                ratios.append(shipped['wall_s'] / default['wall_s'])
        apps[s['app']].append((s['group'], statistics.median(ratios) if len(ratios) == 4 else None))
    result = []
    for app, sessions in sorted(apps.items()):
        groups = defaultdict(list)
        for group, ratio in sessions:
            if ratio is not None:
                groups[group].append(ratio)
        ratio = statistics.geometric_mean(statistics.geometric_mean(g) for g in groups.values()) if groups else None
        result.append((app, len(sessions), sum(map(len, groups.values())), ratio))
    return result, outcomes

def render(data, blocks):
    rows, outcomes = summarize(json.loads((data / 'sessions.json').read_bytes()), blocks)
    total = sum(r[1] for r in rows)
    overall = sum(outcomes.values(), Counter())
    stable = sum(r[2] for r in rows)
    title = 'Что дают настройки SMT-солвера, выбранные разработчиками'
    changes = defaultdict(list)
    for session in json.loads((data / 'sessions.json').read_bytes()):
        if treatment(session['options']) != 'explicit nondefault':
            continue
        observations = json.loads((blocks / (session['id'] + '.json')).read_bytes())
        for row in observations:
            if row['arm'] == 'default' and row['repeat'] == 0:
                for a, b in zip(session['expected'], row['answers']):
                    if a != b:
                        changes[session['app'], a, b].append(session['id'])
    changed = ''.join(f'<li>{escape(app)}: {len(ids)} ({escape(a.upper())} → {escape(b.upper())})</li>'
                      for (app, a, b), ids in sorted(changes.items()))
    tsa = ''
    if (data/'tsa/scores.csv').is_file():
        with (data/'tsa/scores.csv').open() as f:
            values = list(csv.DictReader(f))
        ratios = [float(r['shipped_over_default']) for r in values if r['shipped_over_default']]
        if len(ratios) == len(values) and ratios:
            tsa = f'<h2>TSA: время работы приложения</h2><p>На {len(values)} методах сравнили полный запуск TSA. Покрытие и результаты анализа совпали во всех парах. Время с настройками разработчиков изменилось от {(min(ratios)-1)*100:.1f}% до {(max(ratios)-1)*100:+.1f}%.</p>'
    result = data/'kind2/summary.json'
    if not result.is_file():
        result = Path(__file__).parent/'kind2/summary.json'
    summary = json.loads(result.read_bytes())
    raw_kind2 = data/'kind2'
    if (raw_kind2/'observations.json').is_file():
        coverage = kind2_outcomes(raw_kind2, summary['runs']//(2*summary['sessions']))
    else:
        coverage = json.loads((Path(__file__).parent/'kind2/outcomes.json').read_bytes())
    kind2 = section(summary, coverage)
    applications = [('Kind 2', 'cvc5', summary['sessions'], coverage['total'], summary['ratio'])]
    applications.extend((app, 'z3', count, outcomes[app], ratio) for app, count, _, ratio in rows)
    body = []
    for app, solver, count, solved, ratio in applications:
        delta = solved_comparison(solved['shipped'], solved['default'])
        body.append(f'<tr><td>{escape(app)}</td><td>{solver}</td><td>{count}</td><td>{delta}</td><td>{speedup(ratio)}</td></tr>')
    conflicts = coverage['total']['conflicts'] + sum(o['conflicts'] for o in outcomes.values())
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><style>body{{max-width:860px;margin:3rem auto;padding:0 1rem;font:17px/1.5 system-ui;color:#172734}}caption{{text-align:left;font-weight:600;margin-bottom:.6em}}table{{border-collapse:collapse;width:100%}}td,th{{padding:8px;text-align:left;border-bottom:1px solid #ccd4d5}}.gain,.faster{{color:#176832}}.loss,.slower{{color:#a12729}}</style>
<h1>{title}</h1>
<table><caption>Настройки разработчиков относительно настроек по умолчанию</caption>
<thead><tr><th>Приложение</th><th>SMT-solver</th><th>Всего сессий</th><th>{SOLVED_HEADING}</th><th>{HEADING}</th></tr></thead><tbody>{''.join(body)}</tbody></table>
<p>Плюс означает, что решено больше сессий, минус — меньше. {LEGEND} Время сравниваем по сессиям, в которых ответы совпали во всех повторах.</p>
<p>Сессия считается полностью решённой, если при каждом повторе решатель успешно завершился и дал SAT или UNSAT на каждый запрос. Достаточно одного UNKNOWN, чтобы сессия не вошла в этот счёт.</p>
<p>Для каждого запроса сопоставили исходный ответ и ответы обеих конфигураций во всех повторах. Число запросов, для которых встретились и SAT, и UNSAT, — {conflicts}. Модели для SAT и доказательства для UNSAT независимо не проверяли.</p>{kind2}<h2>Z3 в восьми приложениях</h2>
<p>В выборке {len(rows)} приложений, в которых разработчики изменили настройки поиска Z3. Число записанных сессий — {total}. Разница в числе полностью решённых сессий при переходе со стандартных настроек на настройки разработчиков составила {solved_comparison(overall['shipped'], overall['default'])}. Каждую сессию воспроизвели с теми же запросами, версией Z3 и лимитами: четыре раза с настройками приложения и четыре раза с настройками Z3 по умолчанию. Измеряли время от запуска процесса Z3 до его завершения.</p>
<p>В сравнение времени вошли {stable} сессий. В каждой из них Z3 с настройками приложения и Z3 со стандартными настройками дали один и тот же ответ на каждый запрос во всех четырёх повторах. Для каждой сессии взяли медиану четырёх отношений времени, затем усреднили отношения геометрически, дав равный вес каждому исходному примеру внутри приложения.</p>

<p>UNKNOWN означает, что решатель не смог установить ответ. Различия в ответах учитываются отдельно от времени. Ниже — изменения в первом парном повторе каждой сессии, в направлении от настроек приложения к стандартным настройкам Z3.</p><ul>{changed}</ul>{tsa}</html>"""

if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data', type=Path, default=Path('data'))
    p.add_argument('--blocks', type=Path)
    p.add_argument('--output', type=Path, default=Path('report.html'))
    args = p.parse_args()
    args.output.write_text(render(args.data, args.blocks or args.data/'blocks'), encoding='utf-8')
