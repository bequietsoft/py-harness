# TOCR MVP
Минимальный движок ранжирования пространства решений S(R) по метрике
E = M * f(n)^2. Ядро не исполняет код и не зависит от py-harness, MCP или LLM:
исполнение подключается адаптером (Runner).

## Состав пакета
  tocr/core.py — схема, метрика E = M·f(n)², поиск n* (чистая математика, ноль исполнения);
  tocr/store.py — загрузка YAML-карточек;
  tocr/runner.py — интерфейс Runner + subprocess-адаптер (чек R: stdout_exact, returncode, file exists);
  tocr/cli.py — команды rank, crossover, run, audit;
  examples/hello.yaml, examples/sync.yaml — две карточки из эксперимента;
  tests/test_hello.py, README.md.

## Установка зависимостей
```bash
  pip install pyyaml
```

## Карточка
YAML с четырьмя сущностями: 
  `result` (R — машинно проверяемое пост-условие),
  `cards` (элементы S(R): объекты O, связи C, масса M, сложность f),
  `weights` (нормализация M в одну валюту).

## CLI
```bash
  python -m tocr.cli rank      examples/hello.yaml --n 1000   # сортировка S(R) при нагрузке n
  python -m tocr.cli crossover examples/hello.yaml            # точки n* для пар карт
  python -m tocr.cli run       examples/hello.yaml            # исполнение карт по порядку E, до первого R OK
  python -m tocr.cli audit     examples/hello.yaml            # объекты вне композиции (балласт)
```

## Эксперимент
```bash
  python -m tocr.cli rank examples/hello.yaml --n 1000
  python -m tocr.cli crossover examples/sync.yaml
  python -m tocr.cli run examples/hello.yaml
```

## Результаты эксперимента (2 карточки)
Hello world (R проверяется автоматом):
- При n = 1 лидирует cached-template (E = 150) — минимальная масса, LLM не участвует вовсе;
- direct-generate (E = 1502) — второй, fix-loop (E = 3010) — третий;
- Прогон: первая карта дала R OK с первого раза, свёртка остановилась — кэш-первый принцип работает из коробки.

Межсистемное взаимодействие (polling против брокера):
- При n = 1 побеждает polling (7500 против 60000);
- При n = 100 брокер (60000 против 75 млн);
- Кроссовер посчитан: n* ≈ 2,83 — брокер окупает свою массу уже на третьем «изменении». Это живая демонстрация утверждения 2: решение мигрирует по списку при росте n.

## Замечания
- Метрика a priori: карты без exec — «плановые» (например, кэш-шаблон, у которого
  в MVP нет реального хранилища заметок). Если a priori-лидер падает на R,
  ранжирование само подталкивает к следующей карте — это и есть движение по S(R);
- crossover ищется перебором по логарифмической сетке; для аналитики достаточно;
- в следующую итерацию стоит добавить предупреждение «mass-ключ без веса».
