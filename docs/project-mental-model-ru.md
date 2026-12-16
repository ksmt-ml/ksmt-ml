
Этот документ — точка входа для человека, который хочет понять проект перед
запуском или изменением кода. Статус описывает ветку
`feature/additional-search-providers` по состоянию на 2026-12-16; точные
проверенные revision для smoke указаны в отдельном guide.

## За одну минуту

**Цель проекта — не обучить модель ради модели, а улучшить работу SMT-солвера на
прикладных нагрузках без потери корректности.**

Для этого есть два независимых способа:

1. **Search provider** уже существует: алгоритм предлагает конфигурации, реальный
   evaluator измеряет их, а лучшая корректная конфигурация применяется к свежему
   солверу.
2. **Inference provider** отложен: заранее обученная модель могла бы предсказывать
   конфигурацию без дорогого поиска, но обученной ONNX-модели и bundle пока нет.

Два важных уточнения:

- проект не ограничен эволюционными алгоритмами: Random Search, ES, SMAC
  (**сам использует ML — Random Forest**), ParamILS (итеративный локальный
  поиск), TPE (отношение плотностей good/bad), MCTS (планирование на дереве)
  и MAP-Elites (quality-diversity архив) — разные способы поиска;
- инфраструктура во многом работает, но «осталось только исследовать алгоритмы»
  неверно: ещё нужны сквозное доказательство пользы, packaging, изоляция и resume.

**Конкретные эксперименты уже можно запускать.** Search provider действительно
подбирает конфигурации на реальном cvc5, сохраняет кандидатов и наблюдения и
применяет выбранный patch к свежей TSA. Для исследования не требуется ни ONNX, ни
заранее доказанное ускорение. Если correctness или performance gate не пройден,
результатом эксперимента должны быть отклонение кандидата или выбор defaults, а не
его автоматическое развёртывание.

## 1. Карта понятий

```mermaid
flowchart LR
    Goal["Улучшить прикладную работу cvc5<br/>без correctness-регрессий"]
    Goal --> Search["Search provider<br/>реальные измерения во время поиска"]
    Goal --> Inference["Inference provider<br/>быстрое предсказание без runtime-поиска"]

    Search --> RS["Random Search<br/>обязательный baseline"]
    Search --> ES["Evolutionary Search<br/>эволюция распределения кандидатов"]
    Search --> SMAC["SMAC<br/>Random Forest + acquisition"]
    Search --> NEW["ParamILS / TPE / MCTS / MAP-Elites<br/>добавлены в feature-ветке"]
    Search --> LLM["LLM / агенты<br/>экспериментальные варианты"]

    Inference --> Future["ONNX bundle<br/>пока не создан"]

    RS --> Candidate["Candidate configuration"]
    ES --> Candidate
    SMAC --> Candidate
    NEW --> Candidate
    LLM --> Candidate
    Future --> Candidate

    Candidate --> Validation["Parameter-space validation"]
    Validation --> Evaluation["Evaluator + correctness gate"]
    Evaluation --> Evidence["Holdout / sealed evidence"]
    Evidence --> Fresh["Fresh solver / fresh TSA"]
```

Random Search, ES, ParamILS и MAP-Elites не обучают модель стоимости. SMAC
обучает surrogate внутри поиска, TPE оценивает отношения плотностей good/bad по
наблюдениям, MCTS планирует роллауты на дереве, но все семь — search providers:
каждый принятый кандидат измеряется на реальном солвере.
Inference provider — отдельный способ получить конфигурацию, а не обязательная
конечная стадия search.

Термины подробно определены в [GLOSSARY.md](../GLOSSARY.md).

## 2. Кто за что отвечает

```mermaid
flowchart LR
    App["TSA или другое приложение<br/>workload, запуск, correctness, артефакты"]
    KSMT["KSMT<br/>KSolverProfile и observation-only profiling"]
    Tuner["ksmt-ml-tuner<br/>JVM API, budget, lifecycle,<br/>validation, fallback, worker host"]
    ML["ksmt-ml<br/>Search worker (7 стратегий),<br/>эксперименты, datasets, evidence"]
    Solver["cvc5<br/>реальные измерения"]

    App --> KSMT
    KSMT --> App
    App <--> Tuner
    Tuner <--> ML
    App <--> Solver
```

| Репозиторий | Владеет | Не должен владеть |
|---|---|---|
| `ksmt` | Контрактом и записью профиля инкрементальной solver-сессии | Выбором конфигурации и прикладным запуском |
| `tsa` | Workload, capture, replay evaluator, полным анализом и его результатами | Алгоритмами поиска (RS/ES/SMAC и новыми) |
| `ksmt-ml-tuner` | JVM-границей, протоколом, бюджетом, отменой, валидацией и fallback | Обучением моделей и прикладной correctness-политикой |
| `ksmt-ml` | Search worker, экспериментальными campaigns, обучающими данными и evidence | Публичным JVM API приложения |

Главное правило безопасности: выбранная конфигурация применяется только к
**fresh solver до первого assertion**. Активный солвер не перенастраивается.

## 3. Как работает search внешнего worker

```mermaid
sequenceDiagram
    autonumber
    participant App as TSA / приложение
    participant Host as JVM tuner host
    participant Worker as Python worker
    participant Solver as Fresh cvc5

    App->>Host: Workload + budget + parameter space
    Host->>Worker: INITIALIZE
    Worker-->>Host: READY
    loop Пока есть budget и trials
        Host->>Worker: ASK
        Worker-->>Host: PROPOSAL (untrusted patch)
        Host->>Host: Проверить envelope и parameter space
        Host->>App: Измерить валидного кандидата
        App->>Solver: Применить patch до assertions и выполнить replay
        Solver-->>App: Ответы, статус, стоимость
        App-->>Host: Cvc5TrialObservation
        Host->>Host: Проверить observation и eligibility
        Host->>Worker: TELL
    end
    Host->>Worker: FINISH
    Worker-->>Host: RESULT
    Host->>Host: Независимо проверить лучшего eligible кандидата
    Host-->>App: UseConfiguration или KeepDefaults
    App->>App: Применить принятую конфигурацию к новому анализу
```

Worker выбирает следующего кандидата, но не управляет TSA, не решает, какой ответ
корректен, и не может сам расширить бюджет. Host не доверяет возвращённому
финалисту без собственной истории успешных измерений.

## 4. Search и inference не смешиваются

| Свойство | Search provider | Inference provider |
|---|---|---|
| Что получает | Workload instances и parameter space | Один совместимый solver profile |
| Что происходит во время применения | Несколько реальных evaluations | Один заранее обученный inference |
| Стоимость | Высокая, зависит от budget | Низкая после офлайн-обучения |
| Текущее состояние | Source-tree worker знает 7 стратегий (protocol v1); TSA smoke и JVM host пока только v0 с тремя алгоритмами | Только контракты и stubs |
| Главный риск | Поиск не окупается или не переносится | Модель не обобщается на новые группы |
| Нужен ли ONNX | Нет | Да, для запланированного bundle |

SMAC может использовать признаки instances и собственную surrogate-модель, но это
всё ещё search provider. ONNX inference не является просто «сохранённым SMAC».

## 5. Лестница доказательств

```mermaid
flowchart TB
    Tests["1. Unit и contract tests<br/>код и границы работают"]
    Smoke["2. Cross-repository smoke<br/>один workload, один seed"]
    Replay["3. Holdout replay<br/>переносится ли solver-level результат"]
    Multi["4. Multi-seed grouped campaign<br/>не зависит ли вывод от удачного seed"]
    E2E["5. Phase 3D<br/>capture + tuning + fresh TSA против default"]
    Release["6. Release readiness<br/>packaging, isolation, resume, rollback"]

    Tests --> Smoke --> Replay --> Multi --> E2E --> Release
```

| Уровень | Текущий вывод |
|---|---|
| Unit / contract | Проверяются в репозиторных checks |
| Cross-repository smoke | Работает: RS/ES/SMAC и fresh-JVM применение (JVM host пока v0) |
| Первый holdout replay | Завершён; ни один кандидат не прошёл gain gate |
| Multi-seed | Общего ускорения нет; один finalist отклонён из-за wrong answers |
| Provider-пилот 7×3×50 и 7×5×100 (replay-level, 12–13.12.2026) | H1 (улучшение над Random ≥5%) пройден у MCTS (+8.4%) и SMAC (+39.4%); H2: положительный перенос только у MCTS (1.01, маргинально), SMAC dev-выигрыш не перенёс |
| Phase 3D | **Не выполнена** |
| Release | Standalone packaging, полная изоляция и resume ещё открыты |

Отрицательный экспериментальный результат не отменяет работоспособность
инфраструктуры. Но работающая инфраструктура не доказывает ускорение.

## 6. Что остаётся делать

### Сначала закрыть честность измерения

- измерить связь replay с полным TSA на нескольких кандидатах;
- выбрать budget split на development, например из `1/99 … 20/80`;
- заморозить TSA-level objective и correctness/coverage policy;
- на новом sealed corpus сравнить полный `capture + tuning + execution` с default;
- учитывать все trials и стоимость профилирования.

Это и есть Phase 3D. Fresh-JVM smoke её не заменяет.

### Затем улучшать методы там, где измерение показывает смысл

- сохранять Random Search как обязательный контроль;
- улучшать ES domain-aware sampling и racing;
- использовать SMAC intensification, instances и censored observations;
- включать multi-fidelity только после проверки rank correlation и top-k recall;
- сравнивать методы на нескольких seed при равном wall-clock budget.

### Параллельно закрыть engineering gap

- standalone worker distribution и воспроизводимый dependency lock;
- JVM-поддержку `cvc5-search-worker-v1` (negotiation, конфиги новых алгоритмов)
  и расширение real smoke до семи алгоритмов;
- зелёный cross-repository CI;
- жёсткую изоляцию native evaluator;
- checkpoint/resume;
- версии, resource limits, telemetry, upgrade и rollback.

### ONNX — только при появлении данных и практической ценности

Сначала нужны независимые traces, стабильная feature/output schema и доказанная
возможность обобщения. Затем имеет смысл обучать простой baseline, экспортировать
ONNX и проверять его против default, best fixed и search. Отказ от premature ONNX —
не отказ от ML вообще: SMAC уже содержит ML.

## 7. Какой guide открыть

- **Проверить рабочий external worker и fresh TSA:**
  [worker-smoke-quickstart-ru.md](worker-smoke-quickstart-ru.md).
- **Запустить baseline, RS/ES/SMAC и holdout на своих FunC contracts:**
  [demo-end-to-end-quickstart-ru.md](demo-end-to-end-quickstart-ru.md).
- **Подготовить доказательный multi-seed эксперимент:**
  [next-multi-seed-experiment-runbook-ru.md](next-multi-seed-experiment-runbook-ru.md).
- **Сравнить семь search-провайдеров на replay-профилях:**
  [provider-search-pilot-runbook-ru.md](provider-search-pilot-runbook-ru.md).
- **Проверить roadmap и exit criteria:** [PROJECT_PLAN.md](../PROJECT_PLAN.md).
- **Посмотреть замороженные результаты:**
  [индекс экспериментов в `main`](https://github.com/ksmt-ml/ksmt-ml/blob/main/docs/experiments/README.md).

Не начинайте с нового алгоритма, если вопрос проекта ещё не отвечает на более
простой: переносится ли текущий кандидат на новую нагрузку и окупается ли полный
запуск. Сначала выберите уровень доказательства, затем соответствующий guide.