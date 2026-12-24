# Классификатор выбора конфигурации cvc5 по контракту (v0)

> Часть серии «подбор конфигурации cvc5 под контракт». Начните с обзора:
> [история и выводы](experiments/config-selection-mvp-v0-ru.md).
> См. также: [oracle-анализ](oracle-analysis-ru.md) ·
> [A/B runner](ab-experiment-ru.md).

Документ описывает эксперимент: можно ли по дешёвым признакам **контракта**
предсказать одну конфигурацию cvc5, которая ускоряет анализ этого контракта, и
обобщается ли это предсказание на контракты, не виденные при обучении.

Это не production-провайдер. Эксперимент проверяет, окупается ли feature-based
селектор над фиксированным портфелем, прежде чем на него тратить бюджет модели.

## Постановка и единица решения

В приложении один контракт обслуживается **одним** свежим solver'ом, и
конфигурация применяется до первой assertion. Поэтому единица решения — контракт,
а не отдельная проверка. Значит, селектор обязан обобщать на **новые контракты**:
на одном контракте любой выбор вырождается в «лучшую фиксированную конфигурацию»
(`bestFixed`), и обучение там нечего показывать.

Данные:

- `N` независимых контрактных workload'ов, каждый — записанные KSMT-профили;
- `K` уже проверенных конфигураций cvc5 (`configs/cvc5-selector-candidates-v1`);
- для пары `(workload, candidate)` измеряется детерминированный replay профилей
  (`configs/cvc5-regular-bv-parameter-space-v0`, cvc5 1.3.4).

Матрица `workload x candidate -> средний логарифмический speedup` и потолок
`oracle / bestFixed` берутся из `cvc5-oracle-analysis-v0`
(`python -m ksmt_ml.oracle`). Кандидат, давший неверный SAT/UNSAT, таймаут
известного статуса или срыв replay, получает hard failure и никогда не может
выиграть workload.

## Признаки контракта

`cvc5-selector-features-v0` (`src/ksmt_ml/selector_features.py`) — детерминированная
проекция всех regular-bv профилей workload'а в один вектор фиксированного порядка:

- структурные агрегаты `ksmt-query-features-v0` (`treeNodeCount`, `uniqueNodeCount`,
  `assertionCount`, число function applications, uninterpreted constants, quantifiers);
- нормированные гистограммы операторов, сортов и разрядностей битвекторов;
- статистика проверок (число check'ов, SAT/UNSAT/UNKNOWN).

Гистограммы нормируются в доли, чтобы контракт с тысячей проверок был сравним с
крошечным. Порядок признаков зафиксирован (`FEATURE_KEYS`), версия схемы входит в
отчёт. Извлекаются только regular-bv профили; остальные роли игнорируются.

## Селекторы и честная оценка

`src/ksmt_ml/selector.py` обучает классификаторы (scikit-learn) и всегда сравнивает
их с тремя базлайнами:

| Селектор | Что это |
|---|---|
| `default` | пустой patch, speedup `1.0` по построению |
| `bestFixed` | лучшая конфигурация, выбранная **только на dev** |
| `oracle` | лучшая конфигурация под каждый workload — потолок |

Модели: `dummy` (контроль, всегда большинство), `decision_tree`,
`random_forest`, `logistic_regression`, `nearest_neighbor` (простая
детерминированная эвристика по профилю).

Основной режим — **leave-one-contract-out**: для каждого контракта обучаемся на
остальных и предсказываем ровно одну конфигурацию для него. Дополнительно можно
задать замороженный `--holdout` (обучение на dev, одна оценка на holdout).

Безопасность: если предсказанный кандидат недопустим (ineligible) на workload,
происходит fallback на `default`; число fallback'ов публикуется.

Метрики на отложенных контрактах:

- геометрический speedup выбранной конфигурации против `default`, `bestFixed` и
  `oracle`;
- top-1 recall (угадали фактического победителя);
- доля workload'ов с положительным эффектом;
- paired bootstrap 95% интервал разницы `selected - bestFixed`.

Gate: модель полезна только если `mean(log speedup)` над `bestFixed` строго
положителен и объявленный `--minimum-gain` превышен. Иначе результат
отрицательный и feature-бюджет не оправдан.

## Запуск

Матрица измеряется один раз (Windows, JDK 17, `PYTHONPATH=src`):

```powershell
python -m ksmt_ml.oracle `
  --captures-dir experiments/captures `
  --candidates-dir configs/cvc5-selector-candidates-v1 `
  --default-candidate configs/cvc5-regular-bv-default-v0.json `
  --parameter-space configs/cvc5-regular-bv-parameter-space-v0.json `
  --tsa-cli-jar ../tsa/tsa-cli/build/libs/tsa-cli.jar `
  --work-dir experiments/oracle/selector-v1 `
  --output experiments/oracle/selector-v1/report-v1.json `
  --repetitions 1 `
  --exclude-workload poolold `
  --reuse-cache
```

Два кандидата `solve-bv-as-int` заведомо дороги (замедляют replay) и часто
теряют корректность, поэтому исключены из `configs/cvc5-selector-candidates-v1`
и оставлены как негативные контроли вне измерения. `--reuse-cache`
переиспользует уже записанные отчёты replay вместо повторного запуска cvc5.
`poolold` исключён, так как его default-replay упирается в known-status timeout.

Затем селекторы (leave-one-contract-out):

```powershell
python -m ksmt_ml.selector `
  --oracle-report experiments/oracle/selector-v1/report-v1.json `
  --captures-dir experiments/captures `
  --output experiments/oracle/selector-v1/selector-v1.json `
  --models dummy,decision_tree,random_forest,logistic_regression,nearest_neighbor
```

Всё под `experiments/` не коммитится.

## Замечания и ограничения

1. **Мало контрактов.** Межконтрактный вывод силён ровно настолько, сколько
   независимых контрактов в корпусе. При малом `N` leave-one-contract-out
   остаётся единственным статистически честным режимом.
2. **Потолок.** Верхняя граница любого селектора — `oracle / bestFixed`. Если
   она близка к `1.0`, feature-модель окупиться не может.
3. **`solve-bv-as-int`.** Кандидаты с этой опцией исторически дороги и часто
   нарушают корректность; в измеряемом портфеле они исключены и оставлены как
   негативные контроли.
4. **Replay, не полный TSA.** Ускорение на replay профилей не доказывает
   ускорение полного анализа — это отдельная end-to-end проверка.
5. **Warm start.** Горячий старт поиска (SMAC с `additionalInitialConfigurations`,
   инициализированным предсказанием модели) описан как расширение; для него
   нужен search-контур (`make search-env`), которого в текущем окружении нет.

## Результаты (selector-v1)

Корпус: 8 захваченных контрактов, 7 пригодны. `poolold` исключён: на его
default-replay один check уходит в known-status timeout, поэтому default
недопустим и workload нельзя корректно сравнивать. Пул
`configs/cvc5-selector-candidates-v1` — 31 кандидат; ещё два (`solve-bv-as-int`)
исключены как заведомо дорогие и оставлены негативными контролями.

### In-sample (портфель целиком)

```text
default      = 1.0000x
bestFixed    = 1.0174x   (symmetry-breaker-false)
oracle       = 1.0717x
ceiling      = 1.0533x   (5 разных победителей из 7 workload'ов)
```

Победители по контрактам (speedup vs default):

| Контракт | Победитель | Speedup |
|---|---|---|
| eqaebd | bv-gauss-elim-true | 1.053 |
| eqb7orui | ext-rew-prep-agg | 1.102 |
| eqcnke | simplification-none | 1.092 |
| eqcyu8 | static-learning-false-simplification-none | 1.203 |
| mvp-eqcv | static-learning-false-simplification-none | 1.021 |
| mvp-integer-underflow | arrays-eager-index-false | 1.042 |
| tinlock | simplification-none | 1.001 |

### Leave-one-contract-out (честно, out-of-sample)

| Селектор | selected | bestFixed (dev) | oracle | top-1 | useful |
|---|---|---|---|---|---|
| dummy (control) | 0.9440x | 0.9163x | 1.0717x | 0.29 | False |
| decision_tree | 0.9799x | 0.9163x | 1.0717x | 0.00 | False |
| random_forest | 0.9636x | 0.9163x | 1.0717x | 0.00 | False |
| logistic_regression | 0.9705x | 0.9163x | 1.0717x | 0.00 | False |
| nearest_neighbor | 0.9647x | 0.9163x | 1.0717x | 0.00 | False |

### Вывод

- **Потолок (1.053x) не переносится.** На отложенном контракте перенос
  «лучшей фиксированной», выбранной на остальных, даёт `0.9163x` — то есть
  одна перенесённая конфигурация **вредит** относительно default.
- **Селекторы бьют этот слабый перенос** (0.94–0.98x > 0.9163x), но **не бьют
  default** (все < 1.0). Gate `useful` поэтому ложно для всех моделей.
- **top-1 recall ≈ 0.** При `N=7` классификатор не восстанавливает победителя:
  in-sample гетерогенность (5/7) — артефакт малого корпуса, а не обучаемый
  сигнал.

Итог v0 — **отрицательный результат**: на этом корпусе feature-based селектор
не окупается, а видимый in-sample потолок не обобщается. Это согласуется с
прошлыми отрицательными кампаниями (`docs/experiments/README.md`). Для
положительного вывода нужен существенно больший независимый корпус и sealed
grouped evaluation, а не дообучение на тех же 7 контрактах.

Артефакты (вне Git): `experiments/oracle/selector-v1/report-v1.json`,
`experiments/oracle/selector-v1/selector-v1.json`.
