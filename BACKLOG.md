# BACKLOG

## Память
+ Индекс vault (vault_index.py): заголовки, [[линки]], термины, префиксный поиск, BM25
+ MCP-сервер тулов (mcp_server.py): search / read_note / write_note, --test
+ Нумерованные ссылки заметок: search отдаёт [N], read_note(path="1") через LAST_HITS
+ Мост в ph.py (mcp_client.py): McpBridge, тула в TOOL_SPECS/RUNNERS, строка в system prompt
+ Цель «vault report requires a read_note» (done-цель в DEFAULT_GOALS, ph.py)
+ Регистронезависимая проверка ошибок тула (ok = not report.lower().startswith("error"))
+ Регрессионный тест read_note ref-check (run_test_memory.sh): нумерация, LAST_HITS, miss → подсказка
+ Чистый вывод --test (печать r.data вместо CallToolResult-простыни)
+ Заголовок note: в read_note — якорь против чтения не той заметки
+ Счётчик повторных чтений (_READS): мягкий повтор = половина текста, живёт между задачами
+ Свип tool-отчётов после задачи (ph._sweep, cfg.tool_sweep_limit)
+ Done-цель «финальный доклад цитирует имя прочитанной заметки» (_g_note_cited; trace хранит result vault-тулов)
+ Закрыто: точный каскад имён в search не нужен — выбор топ-хита стабилен (3/3 на e00/e10)
- Прогон e00/e10 на другом материале: несколько read_note подряд, доклад в регламент «1-2 предложения»
- LSP: ручная проверка в редакторе — definition по [[ссылке]], references по термину (lcp.py готов)
- RAG: векторный слой после живых прогонов — enable_rag в vault_index, флаг --rag (отложен не случайно)
- (отложено) trim по весу, а не по счёту — свип снял пожар; вернуть, когда длинные сессии начнут давить

## Рефакторинг #1 — «Модульный вид с плагинами»
+ Ф0. Коммит зелёного состояния; публичное API ph.py зафиксировано (список ниже в Ф0-замечании)
+ Ф1. src/goals.py: Goal + DEFAULT_GOALS + _g_*; ph.py — фасад-реэкспорт; юниты зелёные
+ Ф2. src/tools/: base.py (регистр, @tool, sandboxed, resolve_path) + files.py
      (write/read/list/delete/execute); VAULT_TOOLS → свойство тула; зелёные
- Ф3. src/model.py: trim, stream_chat, _stream_read, _normal, _LAST_PROMPT → состояние модуля model; зелёные
- Ф4. src/agent.py: Agent/Res/Task/_sweep из ph.py; ph.py = фасад + CLI
      (проверить существующий src/agent.py — мёртвый? удалить)
- Ф5. connect_* API: единая точка подключения плагинов в main
      (tools.files, tools.memory через mcp_client, shortcuts, goals)
- Ф6. shortcuts как данные (shortcuts.json); REPL читает словарь
- Ф7. (отложено) Backend-интерфейс модели — при втором бэкенде
+ Правило: один шаг = один коммит, ./tests/run_test_tools.sh зелёный до и после
- Долг: переименовать _sbx_* в публичные имена тестов после Ф2

### Ф0-замечание: публичное API ph.py (заморозка)
- тула: run_write, run_read, run_list, run_delete, run_execute; clear_sandbox
- песочница: _sbx_path, _sbx_has, _sbx_exe_fresh, _sbx_content, _sbx_cpp_count
- петля: Agent(chat=, max_runs=, .handle, .trace, .context, .goals); Res(поля dataclass); Task(text, goals, budget)
- цели: Goal(describe, check, at); DEFAULT_GOALS; _g_note_cited
- модель: trim(history, real_used); BUILD_RECIPES, RUN_RECIPES
- плагины: TOOL_SPECS, RUNNERS (расширяемые — контракт connect_*), make_tools
- cfg: home, max_sentence, tool_sweep_limit, max_runs, system_prompt (и остальные поля — читаются по месту)
- schema trace-записи: {name, ok, target, error} + result (vault-тулы)

## TOCR (tocr-mvp)
+ Ядро: core.py (метрика E = M·f(n)², поиск n*), store (YAML-карточки),
  runner (subprocess-адаптер, чек R: stdout_exact / returncode / file_exists)
+ CLI: rank / crossover / run / audit; карточки examples/hello.yaml, sync.yaml
+ Эталон воспроизведён на реальной лабе: rank 150/1502.4/3e9 (n=1000),
  crossover n*=2.831, свёртка останавливается на первой карте; test_hello.py зелёный
- ФT1. HarnessRunner: адаптер тулов py-harness (write/compile/run) под
      интерфейс call/check; подключение в Рефакторинг #1 Ф5 (connect_*)
- ФT2. Предупреждение «mass-ключ без веса» (молчаливая нормализация маскирует опечатку)
- ФT3. Подмена python3 → sys.executable в subprocess-адаптере (портативность win/linux)
- ФT4. precondition для a priori-карт (file_exists) — пропуск без запуска
- ФT5. Свёртка агента: tocr rank перед прогоном задачи (hello world на lfm3:1.7b)
- (отложено) автосинтез карт, UI, БД — вторая итерация
+ Правило: один шаг = один коммит (как в Рефакторинге #1)

## Техдолг (не обязательное, можно в любой момент)
- Оформить вывод в консоль (черный фон — салатовые символы)
- Прощание на языке чата
- Самолечение stray '\' (реализация после LSP)
- Тул редактирование (edit)

## Крупный план
+ Базовый агентский цикл (agent-handle-step-finish)
+ Конфиги и инициализация (cfg, init)
+ Базовые тула (read, write, list, execute)
+ Прогрев модели (warmup)
+ Трасса размышлений (agent-trace)
+ Структура проекта в system prompt для всей петли
- Рефакторинг — подключение фич в init (= Рефакторинг #1 выше)
