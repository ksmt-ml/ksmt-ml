# MCTS search provider

Этот документ описывает `mcts-v0` — экспериментальный provider поиска конфигураций cvc5 на основе Monte Carlo Tree Search.

Статус: реализован для durable offline search через `provider_registry`. Публичный CLI `ksmt_ml.tuning`, external Python worker и JVM API пока не добавляют MCTS; для них нужны отдельные integration changes.

## Идея

MCTS строит конфигурацию как последовательность решений:

```text
опция -> значение -> следующая активная опция -> ... -> candidate
```

Каждое реальное измерение кандидата — одна MCTS-итерация. Результат измерения возвращается в дерево как reward, а следующая итерация выбирает путь с помощью UCB.

Такой подход отличается от Random Search и Evolution Search:

- Random Search не использует историю;
- Evolution Search обновляет population после целых поколений;
- MCTS переносит reward сразу по дереву частичных решений и может планировать, какую опцию назначить следующей.

## Алгоритм

### 1. Начальный candidate

Первый proposal всегда default-конфигурация. Она даёт дереву базовую точку и проверяет baseline path.

### 2. Dependency-aware порядок опций

Опции назначаются в deterministic topological order: каждый `activeWhen` parent идёт раньше дочерних опций. Для фиксированного seed последовательность деревьев воспроизводима.

### 3. Selection

На каждом узле выбирается child с максимальным UCB:

```text
meanReward
+ explorationWeight * sqrt(log(parentVisits) / childVisits)
```

Непосещённый child получает приоритет.

### 4. Progressive widening

Узел не расширяется бесконтрольно. Expansion допускается, пока:

```text
childCount < max(1, ceil(sqrt(nodeVisits)))
```

Иначе выбирается существующий child по UCB. Это позволяет дереву углубляться мимо числовых опций, но позже возвращаться к новым expansions.

### 5. Rollout

После selection/expansion оставшиеся активные опции заполняются default-centred rollout:

- значение по умолчанию с вероятностью `1 - rolloutMutationProbability`;
- typed non-default sample с вероятностью `rolloutMutationProbability`;
- invalid candidate resample.

### 6. Real evaluation и backpropagation

Реальный evaluator возвращает `TrialResult`. MCTS преобразует его в cost, затем reward:

```text
cost   = result.cost | timeout penalty | failureCost
reward = -log(max(cost, 1e-12))
```

Reward атомарно применяется ко всем узлам выбранного path. Если несколько pending iterations расширили одно значение, повторный expansion reconcile с уже committed child и не потребляет finite untried value дважды.

### 7. Duplicate rejection

`reject()` удаляет pending proposal, но не применяет reward. Это соответствует общему durable runner: duplicate candidate не расходует evaluation slot.

## Параметры

| Параметр | Default | Смысл |
|---|---:|---|
| `explorationWeight` | `sqrt(2)` | Коэффициент exploration в UCB. |
| `rolloutMutationProbability` | `0.05` | Вероятность non-default выбора во время rollout. |
| `failureCost` | `exp(5) * 10` | Cost для failed/crashed observation, если нет отдельного timeout penalty. |
| `seed` | обязателен | Seed генерации rollout/expansion. |
| `instanceId`, `evaluationSeed`, `repetition`, `budget` | по контракту trial | Immutable coordinates checkpoint. |

Кандидаты проходят через `normalize_candidate`, поэтому conditional options, constraints и typed domains сохраняют общий evaluator semantics.

## Контракт

Algorithm ID:

```text
mcts-v0
```

Sampling policy:

```text
progressive-widening-mcts-v0
```

Offline strategy contract:

```json
{
  "name": "mcts-v0",
  "seed": 17,
  "samplingPolicy": "progressive-widening-mcts-v0",
  "explorationWeight": 1.4142135623730951,
  "rolloutMutationProbability": 0.05,
  "failureCost": 1484.131591025766
}
```

Versioned checkpoint:

```text
cvc5-mcts-state-v0
```

Checkpoint содержит:

- recursive MCTS tree;
- lazy `untriedValues` для finite domains;
- visit counts и total rewards;
- `nextProposalIndex`, `observationCount`, `rolloutCounter`;
- полный pending path и expansion index;
- seed, parameter-space hash и immutable trial coordinates.

`restore()` валидирует immutable fields, дерево, pending identity и path перед тем, как заменить состояние. Resume после `ask`, но до `tell` сохраняет uninterrupted logical sequence.

## Использование через registry

```python
from ksmt_ml.provider_registry import construct_offline_strategy

contract = {
    "name": "mcts-v0",
    "seed": 17,
    "samplingPolicy": "progressive-widening-mcts-v0",
    "explorationWeight": 2 ** 0.5,
    "rolloutMutationProbability": 0.05,
    "failureCost": 1484.131591025766,
}

strategy = construct_offline_strategy(
    contract,
    parameter_space,
    instance_id="whole-workload-v0",
)

request = strategy.ask()
# передать request.candidate в общий evaluator
# strategy.tell(result) после измерения
# strategy.snapshot() для durable checkpoint
```

## Что показал replay-level pilot

В параллельной кампании `7 providers × 5 seeds × 100 evaluations` MCTS дал:

- median paired improvement vs Random: **+8.38%**;
- H1 threshold `>= +5%`: **pass**;
- median search wall: **918.7 s** против **721.3 s** у Random;
- median holdout speedup: **1.0105×**.

Per-seed improvement vs Random:

| Seed | Improvement |
|---|---:|
| 17 | −70.3% |
| 23 | +8.4% |
| 31 | +11.9% |
| 41 | +13.6% |
| 53 | −3.2% |

Это означает, что MCTS выигрывает на 3 из 5 seeds, но дисперсия высокая. Без seed 17 H1 по-прежнему проходит, median paired improvement около **+10.2%**.

## Интерпретация

MCTS — наиболее интересный practical candidate из новых методов:

- лучше Random на development replay по paired rule;
- заметно дешевле SMAC;
- имеет устойчивый checkpoint/resume;
- напрямую моделирует зависимости между опциями через дерево.

Но текущий вывод ограничен:

- holdout transfer слабый и неустойчивый;
- 5 seeds недостаточно для сильного статистического claim;
- это replay-level tuning, а не end-to-end TSA acceleration;
- результат может зависеть от workload family.

## Когда MCTS предпочтителен

MCTS имеет смысл пробовать, когда:

- пространство имеет сильные conditional зависимости;
- важны interactions между ранними и поздними опциями;
- есть бюджет минимум на десятки реальных evaluations;
- нужен anytime search с durable resume.

Он менее подходит, когда:

- почти все кандидаты invalid или timeout;
- бюджет очень маленький;
- основная сложность — шум, а не структура пространства.

## Следующие проверки

1. Увеличить число seeds и workload groups.
2. Добавить paired confidence intervals.
3. Проверить MCTS finalists через fresh TSA end-to-end run.
4. Сравнить rollout mutation и exploration weight на frozen development corpus.
5. Оценить economic break-even отдельно от solver-cost improvement.
