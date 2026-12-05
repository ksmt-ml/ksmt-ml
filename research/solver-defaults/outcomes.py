"""Count fully answered sessions and check repeated answers for SAT/UNSAT contradictions."""
from collections import Counter, defaultdict
import json

ARMS = ("shipped", "default")
DEFINITE = {"sat", "unsat"}


def session_outcome(expected, rows, repeats):
    answers = [{value} for value in expected]
    solved = {}
    for arm in ARMS:
        runs = [r for r in rows if r["arm"] == arm]
        if len(runs) != repeats or {r["repeat"] for r in runs} != set(range(repeats)):
            raise ValueError(f"Missing or duplicate repeat for {arm}")
        solved[arm] = int(all(
            r["rc"] == 0 and not r["diagnostic"] and len(r["answers"]) == len(expected)
            and set(r["answers"]) <= DEFINITE for r in runs
        ))
        for r in runs:
            for observed, answer in zip(answers, r["answers"]):
                observed.add(answer)
    solved["conflicts"] = sum(DEFINITE <= observed for observed in answers)
    return solved


def kind2_outcomes(data, repeats):
    sessions = json.loads((data / "manifest.json").read_bytes())["sessions"]
    by_id = defaultdict(list)
    for row in json.loads((data / "observations.json").read_bytes()):
        by_id[row["id"]].append(row)
    totals = Counter()
    models = defaultdict(Counter)
    for session in sessions:
        result = session_outcome(session["expected"], by_id[session["id"]], repeats)
        totals.update(result)
        for model in session["models"]:
            models[model].update(result)
    return dict(total=totals, models=models)


SOLVED_HEADING = "Разница в числе полностью решённых сессий (разработчики − по умолчанию)"


def solved_comparison(shipped, default):
    difference = shipped - default
    if difference == 0:
        return "0"
    if difference > 0:
        return f'<strong class="gain">+{difference}</strong>'
    return f'<strong class="loss">−{-difference}</strong>'
