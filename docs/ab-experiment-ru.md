# A/B эксперимент по конфигурации cvc5 (self-contained runner)

> Часть серии «подбор конфигурации cvc5 под контракт». Начните с обзора:
> [история и выводы](experiments/config-selection-mvp-v0-ru.md).
> См. также: [oracle-анализ](oracle-analysis-ru.md) ·
> [selector](selector-analysis-ru.md).

Скрипт `python -m ksmt_ml.ab_experiment` **сам** проходит весь путь: находит
контракты, измеряет replay-матрицу, обучает модели и пишет отчёт. Запускается
одной командой, повторный запуск дешёвый (переиспользует уже сделанные замеры).

Вопрос эксперимента: **надо ли для конкретного контракта менять дефолтную
конфигурацию cvc5 на конфигурацию, отличающуюся одним параметром** — и может ли
модель решить это по дешёвому профилю нагрузки.

## Что делает программа

1. Находит все пригодные workload'ы в `--captures-dir` (закрытые regular-bv профили).
2. Исключает контракты, у которых даже **default** не проходит replay корректно
   (с записью причины).
3. Собирает портфель: `default` + конфигурации с **одним** изменённым параметром
   (комбинации включаются флагом `--allow-combinations`).
4. Измеряет матрицу `контракт × конфигурация` через replay cvc5 (в каждом
   эксперименте — свежий солвер; неверный ответ / таймаут / сломанный replay →
   кандидат недопустим).
5. Проецирует каждый контракт в вектор `cvc5-selector-features-v0`.
6. Обучает селекторы и оценивает их **leave-one-contract-out** против
   `default` / `bestFixed` / `oracle`.
7. Пишет `report.json` и человекочитаемый `report.md`, печатает вердикт.

## Требования

- JDK 17 в `JAVA_HOME` (как при сборке TSA), собранный `tsa-cli.jar`.
- Python-окружение `ksmt-ml/.venv` с `PYTHONPATH=src` (analysis-env: numpy,
  pandas, scikit-learn).
- Не запускайте параллельно другие тяжёлые процессы (замеры времени).

## Запуск

```powershell
cd D:/KotlinProjects/ksmt-ml
$env:PYTHONPATH = 'src'
.venv\Scripts\python.exe -m ksmt_ml.ab_experiment `
  --captures-dir experiments/captures `
  --tsa-cli-jar ../tsa/tsa-cli/build/libs/tsa-cli.jar `
  --parameter-space configs/cvc5-regular-bv-parameter-space-v0.json `
  --default-candidate configs/cvc5-regular-bv-default-v0.json `
  --candidates-dir configs/cvc5-selector-candidates-v1 `
  --work-dir experiments/ab/ab-v1 `
  --output experiments/ab/ab-v1/report.json `
  --repetitions 2
```

Рекомендации:

- `--repetitions 2` (или `3`) снижает шум; больше повторов → дольше run.
- `--candidates-dir configs/cvc5-selector-candidates-v1` содержит и одноопционные
  флипы, и комбинации; при `--allow-combinations` не указан — берутся только
  флипы одного параметра.
- `--max-candidates N` ограничивает размер портфеля (ускоряет прогон).
- Кэш включён по умолчанию; отключить — `--no-reuse-cache`.

## Добавить больше контрактов (по желанию)

Создайте TSV-файл (поля через TAB) и передайте `--contracts-tsv <файл>`.
Строки, для которых профили уже есть, пропускаются.

```text
# id<TAB>contract.boc<TAB>timeout_seconds[<TAB>data_hex]
mycontract1	D:/path/to/contract1.boc	180
mycontract2	D:/path/to/contract2.boc	120
```

Программа выполнит `tsa-cli.jar boc ... --solver-profile-dir ...` для каждого
контракта. Профиль пригоден только если анализ метода завершился сам
(`state=CLOSED`); иначе контракт будет автоматически исключён на шаге 2.

## Время работы (ориентир)

- 7 контрактов × ~21 флип × `--repetitions 2` → ориентировочно **1–2 часа**
  (основной расход — replay; медленные опции `solve-bv-as-int` исключены из
  портфеля).
- Больше контрактов / повторов / кандидатов → пропорционально дольше.

Запускайте в фоне и следите за логом, например:

```powershell
$p = Start-Process -FilePath '.venv\Scripts\python.exe' `
  -ArgumentList @('-m','ksmt_ml.ab_experiment', <...аргументы...>) `
  -NoNewWindow -PassThru `
  -RedirectStandardOutput "$env:TEMP\ab.out" -RedirectStandardError "$env:TEMP\ab.err"
```

## Где результат

- `--output` (например `experiments/ab/ab-v1/report.json`) — машинный отчёт.
- Рядом `report.md` — читаемая выжимка (ориентиры, таблица параметров с
  `helps/hurts` и 95% интервалом, таблица моделей, вердикт).
- Всё под `experiments/` и не коммитится.

## Как читать вердикт

- `selectors.ceiling = oracle / bestFixed` — верхняя граница выигрыша от выбора.
- Для **каждого** параметра в `report.md`: `speedup`, сколько контрактов
  «помог/повредил», и bootstrap-интервал. Если интервал накрывает 0 — эффекта
  нет.
- Модель полезна (`useful=true`), только если на отложенных контрактах она бьёт
  **и** `default` (>1.0), **и** `bestFixed`. Иначе вывод отрицательный.

## Текущий baseline (для сравнения после вашего запуска)

На закэшированном прогоне (7 контрактов, reps=1) получено: `default=1.000x`,
`bestFixed=1.017x`, `oracle=1.068x`, `ceiling=1.050x`, ни одна модель не `useful`.
