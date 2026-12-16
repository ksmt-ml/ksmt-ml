# Runbook сравнения cvc5 search providers

Этот runbook описывает исследовательский пилот на replay-профилях TSA. Он не является production-интерфейсом и не доказывает end-to-end ускорение TSA.

## Статус (обновлено 2026-12-16)

- Пилот 7×3×50 выполнен полностью: `experiments/provider-comparison-pilot-20261212-v0/analysis-v0.md`.
- Расширенный прогон 7×5×100 выполнен 13.12.2026 в параллельном режиме: `experiments/provider-comparison-7x5x100-parallel-20261213-v0/` (`analysis-v0.md`, `extended-analysis-parallel.md`). Остановленный последовательный прогон сохранён без изменений в `experiments/provider-comparison-7x5x100-20261213-v0/`.
- Вердикты: **H1** (медианное парное улучшение над Random Search ≥ 5%) пройден у MCTS (+8.4%) и SMAC (+39.4%); **H2** — корректность финалистов у всех (0 wrong answers, 0 failed replays), положительный перенос на holdout только у MCTS (`geometricSpeedup` 1.01, маргинально), dev-выигрыш SMAC на holdout не перенёлся (0.91). Это replay-level пилот (1 holdout-профиль cvc5), не production-доказательство ускорения.

## Что сравнивается

Providers:

- Random Search `random-search-v0`;
- Evolution Search `evolution-search-v0`;
- SMAC3 `smac3-v0`;
- ParamILS `paramils-v0`;
- TPE `tpe-v0`;
- MCTS `mcts-v0`;
- MAP-Elites `map-elites-v0`.

Основной режим:

- 7 providers;
- 3 configurator seeds: `17`, `23`, `31`;
- 50 whole-workload evaluations для generic providers;
- 200 per-profile trials для SMAC (`50 × 4 development profiles`);
- 1 holdout repetition для каждого development finalist.

SMAC получает `generic evaluations × profile count` per-profile trials, чтобы количество базовых solver runs было сопоставимым с целыми evaluations generic providers.

Расширенный режим: 5 seeds (`17`, `23`, `31`, `41`, `53`), 100 evaluations, 400 per-profile trials для SMAC, 3 holdout repetitions.

## Workload и артефакты

Development и holdout используют четыре replayable `regular-bv` profiles из frozen campaign `e2e-cvc5-20261126-v0`:

- source dev manifest: `ksmt-ml/experiments/runs/campaigns/e2e-cvc5-20261126-v0/baseline/dev-default-manifest-v0.json`;
- source holdout manifest: `ksmt-ml/experiments/runs/campaigns/e2e-cvc5-20261126-v0/baseline/holdout-default-manifest-v0.json`.

Manifest'ы хранятся вне Git, в основном чекауте `ksmt-ml`; в worktree каталога `experiments/runs` нет. `run-pilot.py` читает их по абсолютному пути в константе `SOURCE_CAMPAIGN` — при переносе на другую машину или в другой checkout поправьте константу в скрипте.

Для пилота используется текущий checked-in guarded parameter space:

- `configs/cvc5-regular-bv-parameter-space-v0.json`;
- `configs/cvc5-regular-bv-default-v0.json`.

Guarded space исключает ранее обнаруженную небезопасную пару `ee-mode=central` + `theoryof-mode=term`. Baselines пересчитываются заново на том же space; старые baseline reports использовать нельзя.

## Требования окружения

`$WT` — корень worktree `ksmt-ml` для ветки `feature/additional-search-providers`
(путь примерный — укажите фактический):

```bash
export WT=~/Study/ksmt-project/.worktrees/ksmt-ml-additional-search-providers
cd "$WT"
uv venv --clear --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements-search.txt
```

TSA CLI должен существовать:

```text
../tsa/tsa-cli/build/libs/tsa-cli.jar
```

Текущий TSA JAR использует Java 21 API `List.removeLast()`, поэтому replay надо запускать с JDK 21:

```bash
export JAVA_HOME=/opt/homebrew/opt/openjdk@21
export PATH="$PWD/.venv/bin:$JAVA_HOME/bin:$PATH"
python3 --version
java -version
```

Требование «только JDK 17» из [worker smoke guide](worker-smoke-quickstart-ru.md) относится к сборке KSMT/tuner из исходников (там `allWarningsAsErrors` ломает сборку на JDK 21) и не противоречит этому runbook: здесь replay выполняется через уже собранный TSA JAR.

## Основной запуск 7×3×50

Runner находится в experiment output и не является стабильным API. Команды ниже предполагают, что файл уже создан по пути `experiments/provider-comparison-pilot-20261212-v0/run-pilot.py`.

```bash
cd "$WT"
export JAVA_HOME=/opt/homebrew/opt/openjdk@21
export PATH="$PWD/.venv/bin:$JAVA_HOME/bin:$PATH"
export PYTHONPATH=src
export PILOT_SEEDS="17 23 31"
export PILOT_EVALUATIONS=50
export PILOT_WALL_SECONDS=1200
export PILOT_PER_TRIAL_TIMEOUT_SECONDS=60
export PILOT_BASELINE_REPETITIONS=3
export PILOT_HOLDOUT_REPETITIONS=1
python3 experiments/provider-comparison-pilot-20261212-v0/run-pilot.py
```

Runner:

1. Фиксирует `design-v0.json` с input hashes, commits, seeds и гипотезами.
2. Пересчитывает dev и holdout default baselines, если их ещё нет.
3. Запускает searches в детерминированном interleaved порядке.
4. Пропускает уже завершённые run directories, поэтому прерванный прогон можно запускать той же командой повторно.
5. Выполняет holdout replay для каждого finalist и пишет итоговый summary.

## Расширенный запуск 7×5×100

Используйте новый output directory, чтобы не смешивать результаты с пилотом и с другими прогонами:

```bash
cd "$WT"
SUFFIX=20261213-v0  # пример; укажите фактическую дату нового прогона
mkdir -p "experiments/provider-comparison-7x5x100-$SUFFIX"
cp experiments/provider-comparison-pilot-20261212-v0/run-pilot.py \
   "experiments/provider-comparison-7x5x100-$SUFFIX/run-pilot.py"

export JAVA_HOME=/opt/homebrew/opt/openjdk@21
export PATH="$PWD/.venv/bin:$JAVA_HOME/bin:$PATH"
export PYTHONPATH=src
export PILOT_SEEDS="17 23 31 41 53"
export PILOT_EVALUATIONS=100
export PILOT_WALL_SECONDS=2400
export PILOT_PER_TRIAL_TIMEOUT_SECONDS=60
export PILOT_BASELINE_REPETITIONS=3
export PILOT_HOLDOUT_REPETITIONS=3

python3 "experiments/provider-comparison-7x5x100-$SUFFIX/run-pilot.py" \
  --output-dir "experiments/provider-comparison-7x5x100-$SUFFIX"
```

Это даст:

- 35 search runs;
- 100 generic evaluations на generic provider;
- 400 per-profile trials на SMAC run;
- пять seeds для устойчивости к configurator seed;
- anytime checkpoints `10/25/50/100`;
- три holdout repetitions для каждого finalist.

### Параллельный режим (использован фактически)

Для ускорения фазы поиска использовался параллельный harness (`run-parallel.py`, `run-one.py`, `run-holdout.py`) в каталоге `experiments/provider-comparison-7x5x100-parallel-20261213-v0`:

- пул воркеров с `MAX_WORKERS = 18` (никогда не превышать); общий кэш между воркерами запрещён;
- durable `state.json`: прерванный прогон продолжается той же командой через resume, а не перезапуском; убитые незавершённые задачи выполняются повторно;
- holdout выполняется отдельно и последовательно (`PILOT_HOLDOUT_REPETITIONS=3`);
- wall-время в параллельном режиме из-за CPU contention завышено и не сравнимо с последовательным прогоном; стоимости оценок, статусы и результаты поиска не затрагиваются (изолированные процессы с отдельными кэшами).

Фактическая стоимость 13.12.2026: фаза поиска 35 задач — ~1 ч 45 мин при 18 воркерах (включая паузу на resume после ручной остановки), holdout — ~15 мин. Статусы CANDIDATE_TIMEOUT / KNOWN_STATUS_TIMEOUT (60 с на trial) — ожидаемая норма, не ошибка задачи.

## Выходные файлы

Основные результаты:

- `design-v0.json` — frozen design и provenance;
- `baseline/*-default-v0.json` — default replay reports;
- `baseline/*-default-manifest-v0.json` — baseline manifests;
- `search/<algorithm>-seed<seed>-v0/` — полные search traces и artifacts;
- `development-summary-v0.json` — промежуточная таблица development runs;
- `holdout-confirmation/candidates/` — finalists;
- `holdout-confirmation/reports/` и `scores/` — holdout replay и score;
- `pilot-summary-v0.json` — development + holdout сводка.

Дополнительно в параллельном режиме:

- `results/` — по одной result-строке на provider×seed;
- `tasks/`, `logs/`, `state.json` — входные задачи, логи воркеров и durable-чекпоинты;
- `analyze-pilot.py`, `extended-analysis-parallel.py` и `analysis-v0.md` / `extended-analysis-parallel.md` — анализ. Перед новым прогоном проверьте OUTPUT-пути в скриптах анализа: они обычно захардкожены на прошлую кампанию.

## Метрики и интерпретация

Development metrics:

- `bestEligibleCost` — лучший корректный normalized cost;
- `anytimeBestEligibleCost` — лучший cost на 10, 25, 50 и 100 evaluations;
- `statusCounts` — успехи, timeouts и failures;
- `activeWallSeconds` — фактическая стоимость поиска.

Holdout metrics:

- `geometricSpeedup` — положительный перенос при значении выше `1.0`;
- `wrongAnswerCount` должен быть нулевым;
- `knownStatusTimeoutCount` и `failedReplayCount` показывают стоимость и надёжность finalist.

Исследовательские гипотезы (зафиксированы до прогона; фактические вердикты — в разделе «Статус»):

- **H1:** хотя бы один новый provider даёт median final development cost минимум на 5% ниже Random Search при равном числе evaluations.
- **H2:** development finalists сохраняют correctness и показывают положительный holdout transfer.

Три seeds дают только первый исследовательский сигнал. Это недостаточно для сильного статистического вывода. Для претензии на устойчивое превосходство используйте `7×5×100`, grouped corpus, повторные confirmations и отдельный fresh-TSA stage.

## Ограничения

- Результат измеряет replay-level tuning, а не end-to-end TSA wall-clock.
- Один workload family нельзя обобщать на другие контракты.
- Общий cache допустим, потому что identity включает candidate, seed, workload, baseline и scoring policy.
- Нельзя менять seeds, thresholds или objective после просмотра holdout.
- SMAC per-profile trials напрямую не сравнимы с whole-workload оценками generic providers — в отчётах обязательна оговорка (см. `extended-analysis-parallel.md`).
- Wall-время параллельного прогона нельзя сравнивать с последовательным.