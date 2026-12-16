# Worker integration smoke за несколько команд

## Что проверяет этот сценарий

```text
Настоящий TSA BoC workload
  -> capture профилей cvc5
  -> JVM tuner host
  -> Python Random Search / evolutionary search / SMAC worker
  -> 8 реальных trials на алгоритм
  -> выбранная конфигурация
  -> отдельная fresh TSA JVM с применённой конфигурацией
```

Это проверка интеграции на одном workload и одном seed, а не оценка ускорения.
Здесь нет holdout, сравнения полного TSA wall time и доказательства Phase 3D.
Сначала прочитайте [ментальную карту](project-mental-model-ru.md), если эти уровни
пока смешиваются.

На ветке `feature/additional-search-providers` Python worker уже знает семь
алгоритмов и говорит на `cvc5-search-worker-v1`, а JVM host из
`ksmt-ml-tuner@main` — только `v0` с тремя алгоритмами. Этот smoke проверяет
контур трёх оригинальных алгоритмов; семиалгоритмный smoke появится вместе с
JVM-поддержкой `v1`. Сравнение семи провайдеров на replay-профилях описано в
[provider runbook](provider-search-pilot-runbook-ru.md).

## 1. Подготовить чистый workspace

Нужны Git, JDK 17, Python 3.12, GNU Make и `jq`. Не используйте JDK 21 для этой
воспроизводимой конфигурации: у проверенного KSMT включён `allWarningsAsErrors`,
который на JDK 21 останавливает сборку на deprecation warnings. Это ограничение
сборки KSMT/tuner из исходников и не противоречит требованию JDK 21 в
[provider runbook](provider-search-pilot-runbook-ru.md): там replay выполняется
через уже собранный TSA JAR, использующий API Java 21.

Команды создают новый каталог и не меняют существующие checkout:

```bash
mkdir ksmt-worker-smoke && cd ksmt-worker-smoke
for repo in ksmt ksmt-ml ksmt-ml-tuner tsa; do
  git clone "https://github.com/ksmt-ml/$repo.git"
done
```

Используйте основные ветки всех репозиториев:

```bash
git -C ksmt checkout main
git -C ksmt-ml checkout main
git -C ksmt-ml-tuner checkout main
git -C tsa checkout master
cd ksmt-ml
```

Проверенный набор:

| Checkout | Commit |
|---|---|
| `ksmt` | `b5c35bb781e927f170f48d5671403431ded7ac52` |
| `ksmt-ml` | `7575ba8ddc3e01b80f7f73e808860196d378ccb5` |
| `ksmt-ml-tuner` | `98d8f3baa2c47710af22ff6622fbceffbde926bb` |
| `tsa` | `a1135ff562c740d0592a8ee56ed66e61bc810b01` |

Для claim-bearing эксперимента зафиксируйте фактические `git rev-parse HEAD` всех
четырёх checkout в provenance.

Для доступа к приватным companion-репозиториям сначала настройте свои Git
credentials. `func` и `fift` здесь не нужны: smoke использует готовый BoC fixture.

## 2. Создать Python-окружение

Не полагайтесь на то, к какой версии указывает системный `python3`:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-search.txt
PATH="$PWD/.venv/bin:$PATH" make check
```

Последняя команда проверяет Python-код, тесты и схемы с Python 3.12 из `.venv`.

## 3. Проверить JVM host

```bash
../ksmt/gradlew -p ../ksmt-ml-tuner \
  -PuseLocalKsmt=true \
  --console=plain check
```

Эти тесты покрывают запуск worker, валидацию, wrong answers, timeout и fallback.

## 4. Запустить настоящий TSA smoke

Скрипт требует новый output directory. Такой вариант создаёт его автоматически:

```bash
RUN_DIR="$(mktemp -d)/cvc5-worker-smoke"
./scripts/smoke-tuning-worker.sh "$RUN_DIR"
```

Успешное завершение содержит три строки:

```text
external-worker random-search-v0: fresh analysis verified
external-worker evolution-search-v0: fresh analysis verified
external-worker smac3-v0: fresh analysis verified
```

Проверить их и посмотреть выбранные конфигурации:

```bash
grep -F 'fresh analysis verified' "$RUN_DIR/smoke.log"
jq . "$RUN_DIR"/worker/*-configuration.json
```

Также сохраняются:

| Файл | Содержимое |
|---|---|
| `$RUN_DIR/revisions.txt` | Ревизии, budgets, checksums и Python dependencies |
| `$RUN_DIR/tsa-live-space.json` | Parameter space, общий для host и worker |
| `$RUN_DIR/smoke.log` | Build, capture, trials и fresh-JVM diagnostics |
| `$RUN_DIR/worker/*-configuration.json` | Принятые конфигурации трёх алгоритмов |

## 5. Если что-то пошло не так

- **`mkdir: File exists`** — выберите новый `RUN_DIR`; скрипт намеренно не смешивает
  результаты разных запусков.
- **`No module named pip`** — создайте заново `.venv` через `python3.12 -m venv`;
  минимальное окружение некоторых `uv`-команд может не содержать pip.
- **Python syntax/type errors** — убедитесь, что `make check` запускается с
  `.venv/bin` в начале `PATH`, как показано выше.
- **`warnings found and -Werror specified`** — переключитесь на JDK 17, как требует
  проверенная конфигурация.
- **Ошибка checkout companion repository** — проверьте доступ к репозиторию и
  выбранную ветку. Для нового эксперимента зафиксируйте все четыре SHA, а не только
  SHA `ksmt-ml`.

## Что делать дальше

- Для development/holdout эксперимента на своих FunC contracts используйте
  [campaign quickstart](demo-end-to-end-quickstart-ru.md).
- Для multi-seed evidence используйте
  [полный runbook](next-multi-seed-experiment-runbook-ru.md).
- Не используйте скорость отдельных trials как production performance claim. Для
  пользователя важна полная стоимость `capture + tuning + fresh TSA`, а не только
  solver replay.
