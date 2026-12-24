# Индекс экспериментов с тюнингом SMT

## Архивы ksmt-ml

| Набор | Запуски и результаты | Полный архив |
|---|---|---|
| Historical smoke v0 | [Provenance](historical-smoke-v0/provenance-summary.json), [confirmation](historical-smoke-v0/confirmation-summary.json), [SHA-256 финального прогона](historical-smoke-v0/final-sha256s-v0.txt). Replay и confirmation завершились. Ни один кандидат не прошёл holdout gate. | `historical-smoke-v0.tar.zst` · [1 942 файла](historical-smoke-v0/FILES.sha256) |
| Multi-seed v0 | [Сводка](multi-seed-v0/aggregate-report-v0.json), [протокол и команды](../next-multi-seed-experiment-runbook-ru.md). Девять поисков, 36 confirmation trials, 16 correctness и 12 performance variants. Общего ускорения не подтверждено. | `multi-seed-v0.tar.zst` · [4 508 файлов](multi-seed-v0/FILES.sha256) |

Оба архива подготовлены локально в каталоге проекта `experiment-archives`
для релиза с тегом `experiment-archive-v0`. Имена, размеры и SHA-256
релизных файлов зафиксированы в [release-assets.json](release-assets.json).
Архивы и контрольные суммы доступны в [релизе experiment-archive-v0](https://github.com/ksmt-ml/ksmt-ml/releases/tag/experiment-archive-v0). Для проверки полного архива сравните
`sha256sum` файла с индексом. Распакуйте архив в пустой каталог и запустите
`sha256sum --strict -c /path/to/FILES.sha256` из корня распакованного набора.
Оба подготовленных архива прошли такую проверку со сверкой числа файлов.

[Исторические метаданные smoke](historical-smoke-v0/archive.json) и
[исторические метаданные multi-seed](multi-seed-v0/archive.json) содержат
SHA-256 исходных упаковок. Подготовленные для релиза файлы упакованы заново
из тех же ведомостей, поэтому у них свои имена и SHA-256.

В multi-seed Random 17 прошёл проверку корректности и дал общее ускорение
0,9888×. Random 23 отклонён после 12 неверных ответов. Ablation воспроизвела
ошибку в четырёх подмножествах с сочетанием `ee-mode=central` и
`theoryof-mode=term`. [Замороженный parameter space](multi-seed-v0/frozen/cvc5-regular-bv-parameter-space-v0.json)
хранит исходные байты для диагностического replay. [Текущий parameter space](../../configs/cvc5-regular-bv-parameter-space-v0.json)
имеет отдельный ID и запрещает эту пару.

## Релизы датасетов команды

| Релиз | Что искать |
|---|---|
| [solver-settings-v2](https://github.com/ksmt-ml/ksmt-ml/releases/tag/solver-settings-v2) | Сравнение настроек разработчиков и настроек по умолчанию для cvc5 и Z3 на девяти приложениях. |
| [solver-defaults-v1](https://github.com/ksmt-ml/ksmt-ml/releases/tag/solver-defaults-v1) | Первая версия конвейера захвата и воспроизведения для сравнения настроек. |
| [kind2-cvc5-v1](https://github.com/ksmt-ml/ksmt-ml/releases/tag/kind2-cvc5-v1) | Сравнение настроек Kind 2 и cvc5 по умолчанию. |
| [cvc5-ai-2026-11](https://github.com/ksmt-ml/ksmt-ml/releases/tag/cvc5-ai-2026-11) | Ноябрьские эксперименты с AI-тюнингом cvc5, протоколы и результаты. |

[Описание девяти приложений и сравнения на вики](https://github.com/ksmt-ml/ksmt-ml/wiki/Планы-и-результаты-экспериментов#что-дают-настройки-cvc5-и-z3-выбранные-разработчиками-приложений).

## Текущие прогоны

| Набор | Где лежат команды и результаты |
|---|---|
| Сквозной smoke KSMT, tuner, TSA и ksmt-ml | [Инструкция локального запуска и проверенные ревизии](../../README.md#cross-repository-smoke). Скрипт сохраняет лог, ревизии, хеши входов и три принятых патча в каталоге прогона. |
| Пилоты от 4 декабря | Локальный каталог проекта `4DEC_NEW_EXPERIMENTS`. Сводки в `pilot-v0`–`pilot-v3`, `selector-v0`, `selector-v1` и `fresh-tsa-v0/RESULTS.md`. Источники и прогоны ожидают отдельной упаковки. |

## Подбор конфигурации cvc5 под контракт (v0)

**Начните здесь:** [история и выводы](config-selection-mvp-v0-ru.md) — полный
путь от идеи (есть ли ускоряющие конфигурации) до ML-селектора и A/B
эксперимента. Итог: потолок in-sample ~+5–6%, но per-contract выбор по профилю
нагрузки **не переносится** на отложенные контракты (модели не бьют ни
`default`, ни `bestFixed`). Полезно участникам, которые занимаются поиском
(RS/ES/SMAC) и моделями выбора конфигурации.

Порядок чтения деталей:

1. [Oracle-анализ потолка](../oracle-analysis-ru.md) — как измеряем, что выбирать.
2. [ML-селектор](../selector-analysis-ru.md) — признаки, обучение, честная оценка.
3. [A/B runner](../ab-experiment-ru.md) — дефолт против изменения одного параметра, команда запуска.
