# Быстрый E2E-запуск cvc5 tuning

## Статус

Этот сценарий запускает полный **экспериментальный** контур на основных ветках:

```text
FunC contract -> TSA -> KSMT profiles -> baseline
  -> Random Search / evolutionary search / SMAC
  -> finalist -> независимый holdout replay -> summary
```

Им можно пользоваться для локальных экспериментов и проверки интеграции. Это пока
не production-фича: нет обученного ONNX-бандла и standalone production worker, а
эти скрипты и прямой запуск TSA не являются стабильным API. Успешный прогон
подтверждает работоспособность контура, но не обещает ускорение новых контрактов.

Этот guide использует прямой experimental campaign runner. Если нужно проверить
source-tree worker из `main`, JSON Lines protocol и применение результата в свежей
TSA JVM, используйте [worker smoke guide](worker-smoke-quickstart-ru.md).
Общая карта находится в [project-mental-model-ru.md](project-mental-model-ru.md).

Campaign runner сравнивает `random/evolution/smac`. Новые провайдеры
(`paramils-v0`, `tpe-v0`, `mcts-v0`, `map-elites-v0`) запускаются через offline
CLI `ksmt_ml.tuning` и сравнительный пилот — см.
[provider-search-pilot-runbook-ru.md](provider-search-pilot-runbook-ru.md).

Полный протокол и правила claim-bearing экспериментов:
[demo-end-to-end-ru.md](demo-end-to-end-ru.md).

## 1. Подготовить checkout

Четыре репозитория должны лежать рядом. Используются `main` в KSMT, tuner и
`ksmt-ml`, а также `master` в TSA:

```bash
mkdir ksmt-project && cd ksmt-project
for repo in ksmt ksmt-ml ksmt-ml-tuner tsa; do
  git clone "https://github.com/ksmt-ml/$repo.git"
done
git -C ksmt checkout main
git -C ksmt-ml checkout main
git -C ksmt-ml-tuner checkout main
git -C tsa checkout master
cd ksmt-ml
```

Проверено на `ksmt@b5c35bb`, `ksmt-ml@7575ba8`, `ksmt-ml-tuner@98d8f3b` и
`tsa@a1135ff`. Для воспроизводимого эксперимента зафиксируйте фактические SHA всех
checkout.

Нужны JDK 17 или 21 (сборка KSMT/tuner на JDK 21 может падать из-за
`allWarningsAsErrors`; replay через готовый TSA JAR, наоборот, требует JDK 21 —
см. [provider runbook](provider-search-pilot-runbook-ru.md)), Python 3.12,
Bash 4+, GNU Make, `jq`, GNU `timeout`, а также `func` и `fift` из
[TON releases](https://github.com/ton-blockchain/ton/releases).
Проверка:

```bash
java -version
python3.12 --version
bash --version
command -v jq timeout func fift
```

На macOS GNU `timeout` и Bash ставятся через Homebrew (`coreutils`, `bash`). Если
`timeout` называется `gtimeout`, добавьте в `PATH` каталог
`/opt/homebrew/opt/coreutils/libexec/gnubin`.

Создайте Python-окружение и проверьте репозиторий:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-search.txt
PATH="$PWD/.venv/bin:$PATH" make check
```

## 2. Выбрать development и holdout workload

Это должны быть независимые контракты, а не разные проверки одного запуска. Для
первого прогона можно взять контракты из TSA:

```bash
CAMPAIGN=my-first-e2e-v0
DEV_CONTRACT="$PWD/../tsa/tsa-test/src/test/resources/contracts/wallet-v3/wallet-v3-code.fc"
HOLDOUT_CONTRACT="$PWD/../tsa/tsa-test/src/test/resources/contracts/highload-wallet/highload-wallet-code.fc"
```

`CAMPAIGN` должен быть новым: скрипт не перезаписывает собранные профили и baseline.
В путях к контрактам не должно быть пробелов.

## 3. Собрать профили

На Linux с доступным пользовательским systemd:

```bash
scripts/capture-func-workload-v0.sh "$CAMPAIGN" dev "$DEV_CONTRACT" 60
scripts/capture-func-workload-v0.sh "$CAMPAIGN" holdout "$HOLDOUT_CONTRACT" 60
```

На macOS пользовательский systemd недоступен. Для smoke-запуска явно используйте
ограничение только JVM heap:

```bash
export CAPTURE_USE_SYSTEMD_SCOPE=0
export CAPTURE_MAX_HEAP_MB=4096
scripts/capture-func-workload-v0.sh "$CAMPAIGN" dev "$DEV_CONTRACT" 60
scripts/capture-func-workload-v0.sh "$CAMPAIGN" holdout "$HOLDOUT_CONTRACT" 60
```

Такой macOS-режим не ограничивает всю native memory и не заменяет изолированный
Linux-запуск. Capture должен завершиться нулевым кодом и сообщить о complete
regular-bv profiles; partial capture использовать нельзя.

## 4. Запустить baseline, три поиска и holdout confirmation

Одна команда выполняет все оставшиеся стадии:

```bash
DEV_BASELINE_REPETITIONS=1 \
SEARCH_BUDGET_SECONDS=20 \
PER_TRIAL_TIMEOUT_SECONDS=10 \
MAX_EVALUATIONS=4 \
EVOLUTION_POPULATION_SIZE=2 \
SMAC_INITIAL_CONFIGURATIONS=1 \
SEARCH_SEED=17 \
CONFIRMATION_REPETITIONS=1 \
MINIMUM_HOLDOUT_PROFILE_COUNT=2 \
MINIMUM_HOLDOUT_IMPROVEMENT=0.000001 \
MINIMUM_POSITIVE_PROFILE_FRACTION=0.000001 \
scripts/run-tuning-campaign-v0.sh all "$CAMPAIGN"
```

Это smoke-параметры: они проверяют всю проводку end-to-end, но не дают
статистически значимого сравнения алгоритмов. Для реальной оценки задайте бюджеты,
повторения и пороги заранее по полному протоколу; не подбирайте их после просмотра
holdout.

## 5. Проверить результат

```bash
jq '.results[] | {
  candidateId,
  eligible,
  profileCount,
  geometricSpeedup,
  wrongAnswerCount,
  knownStatusTimeoutCount,
  failedReplayCount,
  passesReplayGainGate
}' "experiments/runs/campaigns/$CAMPAIGN/confirmation/summary-v0.json"
```

Smoke считается успешным, если команда завершилась нулевым кодом, summary создан,
а у каждого кандидата нет wrong answers, known-status timeouts и failed replays.
`passesReplayGainGate=false` на коротком запуске — нормальный результат, а не ошибка
интеграции. Даже положительный gate подтверждает только replay-level результат;
ускорение полного запуска TSA измеряется отдельно.

Все профили, кеши и run history остаются в `experiments/` и не коммитятся. После
изменения контрактов, кода, seed, таймаутов или бюджетов начинайте новый campaign.
