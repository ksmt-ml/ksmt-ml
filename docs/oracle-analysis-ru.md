# Oracle-анализ фиксированного портфеля конфигураций cvc5

> Часть серии «подбор конфигурации cvc5 под контракт». Начните с обзора:
> [история и выводы](experiments/config-selection-mvp-v0-ru.md).
> См. также: [selector](selector-analysis-ru.md) ·
> [A/B runner](ab-experiment-ru.md).

Документ описывает измерение верхней границы выигрыша от выбора конфигурации
под конкретную нагрузку. Он отвечает на вопрос: **сколько даёт per-workload
выбор из готового портфеля конфигураций, прежде чем обучать какую-либо модель.**

Инструмент не является production-провайдером. Это эксперимент, который
позволяет принять или отклонить решение о разработке feature-based селектора до
того, как на это будет потрачен бюджет.

## Постановка

Даны `K` уже проверенных конфигураций cvc5 и `N` независимых workload'ов.
Для каждой пары `(workload, candidate)` измеряется детерминированный replay
захваченных профилей: конфигурация применяется к свежему solver до первой
assertion, замеряется один и тот же objective.

Объектив (как в `cvc5-evaluator-score-v0`):

```text
cost = non-check solver time
     + time of checks with known SAT/UNSAT status
     + timeout penalties
```

Кандидат, который дал неверный SAT/UNSAT, таймаут известного статуса или
сорванный replay, получает hard failure и **никогда** не может выиграть
workload. Это и есть correctness gate, общий для всех измерений.

## Три селектора

Матрица `workload x candidate` содержит средний логарифмический speedup
относительно свежего default. Из неё выводятся три селектора:

| Селектор | Что это | Зачем нужен |
|---|---|---|
| `default` | пустой patch, speedup `1.0` по построению | нулевая точка |
| `bestFixed` | одна конфигурация с лучшим геометрическим средним speedup по всем workload'ам | сильнейший бейзлайн без feature-бюджета |
| `oracle` | лучшая конфигурация для каждого workload'а | верхняя граница любого per-workload селектора |

`oracle` является потолком, потому что ни один селектор не может выбрать
кандидата лучше, чем фактический победитель этого workload'а.

## Потолок и gate

Отчёт публикует потолок:

```text
ceiling = oracle / bestFixed
```

Если `ceiling` близок к `1.0`, индивидуальный выбор не помогает: одна общая
конфигурация уже почти так же хороша, и feature-based модель не окупится.
Значение по умолчанию для gate — `1.02`; оно объявляется параметром
`--minimum-headroom` до запуска и не меняется после просмотра результата.

Отчёт также публикует:

- `heterogeneity.distinctWinnerCount` — сколько разных конфигураций побеждают;
- `heterogeneity.workloadsWhereWinnerIsNotBestFixed` — где выигрывает не
  `bestFixed`;
- `perCandidate` — eligibility и геометрический speedup каждого кандидата.

## Запуск

```bash
PYTHONPATH=src python3 -m ksmt_ml.oracle \
  --captures-dir experiments/captures \
  --candidates-dir configs/oracle-candidates-mvp-v0 \
  --default-candidate configs/cvc5-regular-bv-default-v0.json \
  --parameter-space configs/cvc5-regular-bv-parameter-space-v0.json \
  --tsa-cli-jar ../tsa/tsa-cli/build/libs/tsa-cli.jar \
  --work-dir experiments/oracle/mvp-v0 \
  --output experiments/oracle/mvp-v0/report-v0.json
```

Схема отчёта — `schemas/cvc5-oracle-analysis-v0.schema.json`.
Всё, что производит команда, лежит под `experiments/` и не коммитится.

## Как получить workload'ы

Workload — это набор *закрытых* профилей TSA в каталоге
`experiments/captures/<workloadId>/rev-0`. Реплей принимает только профили с
`state == "CLOSED"` и `producer.captureComplete == true`; прерванный анализ
таких профилей не даёт.

Профиль закрывается, когда анализ метода завершается **сам**, а не по
таймауту. Поэтому `--timeout` должен быть достаточным, чтобы метод успел
завершиться, иначе профили останутся `ACTIVE` и непригодными.

Захват одного workload'а BoC-контракта (windows-вариант, без systemd):

```powershell
java -Xmx8g -jar ../tsa/tsa-cli/build/libs/tsa-cli.jar boc `
  -i <contract.boc> `
  --analyze-receivers `
  --timeout 150 --solver-timeout 5 `
  --iteration-limit 6 --max-recursion-depth 5 `
  --solver-profile-dir experiments/captures/<workloadId>/rev-0 `
  --solver-profile-run-id <workloadId>-run `
  --solver-profile-workload-id <workloadId> `
  --solver-profile-checkpoint-interval 500 `
  -o <report.sarif>
```

Анализ читает только regular-bv backend. Профили application и
integer-blasted в том же каталоге не мешают: replay отбирает нужную роль.

## Ограничения и честные оговорки

1. **Потолок ограничен портфелем.** `oracle` не может превысить лучший
   кандидат из `K`. Если `K` не покрывает полезные комбинации параметров,
   потолок занижен.
2. **Комплементарность важнее размера.** Наличие многих похожих конфигураций
   не повышает `oracle`; повышают его только конфигурации, выигрывающие там,
   где проигрывают остальные.
3. **Шум требует повторений.** При `--repetitions 1` разница в пределах
   разброса хоста неотличима от сигнала; содержательный вывод требует
   повторений и парной статистики.
4. **Измеряется replay, не полный TSA.** Ускорение на последовательности
   SMT-запросов не доказывает ускорение полного анализа: это отдельная
   end-to-end проверка.
5. **Не смешивать с поиском.** Здесь измеряется фиксированный портфель; это не
   сравнение Random Search, ES и SMAC, у которых другой бюджет и другой вопрос.

