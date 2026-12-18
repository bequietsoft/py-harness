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
+ Прогон e00/e10 на другом материале: несколько read_note подряд, доклад в регламент «1-2 предложения»
+ write_note создаёт родителя session_out перед записью (Errno 2 на чистой лабе)
+ done-цель _g_note_top: доклад опирается на первый хит последнего search
      (e10: модель взяла [2] из 8, дрейф в Catch2; решает харнес, не модель)
+ done-цель _g_no_sbx_memo: write в песочницу после vault-тулов — репромпт
      (e10: сводка ушла в sandbox/мемориум; упрощение — ловит любой write
      после vault-тулов, уточнить по target при сценарии «заметка → файл»)
- (отложено) session_out как кэш: не в дефолтный search (эхо-камера —
  модель цитирует себя); варианты — подсказка read_note при повторе
  или явный доступ по запросу пользователя
- LSP: ручная проверка в редакторе — definition по [[ссылке]], references по термину (lcp.py готов)
- RAG: векторный слой после живых прогонов — enable_rag в vault_index, флаг --rag (отложен не случайно)
- (отложено) trim по весу, а не по счёту — свип снял пожар; вернуть, когда длинные сессии начнут давить

## Рефакторинг #1 — «Модульный вид с плагинами»
+ Ф0. Коммит зелёного состояния; публичное API ph.py зафиксировано (список ниже в Ф0-замечании)
+ Ф1. src/goals.py: Goal + DEFAULT_GOALS + _g_*; ph.py — фасад-реэкспорт; юниты зелёные
+ Ф2. src/tools/: base.py (регистр, @tool, sandboxed, resolve_path) + files.py
      (write/read/list/delete/execute); VAULT_TOOLS → свойство тула; зелёные
+ Ф3. src/model.py: trim, stream_chat, _stream_read, _normal, _LAST_PROMPT; tocr-мост в src/tools/tocr (пути parents[2]) → состояние модуля model; зелёные 21/21
+ Ф4. src/agent.py: Agent/Res/Task/_sweep из ph.py; ph.py = фасад + CLI
      (проверить существующий src/agent.py — мёртвый? удалить)
+ execute: already-built → rerun вместо error (тупик: постчек требовал
      execute, тул его запрещал; q3 валился после 9 шагов)
+ Ф5. connect_* API: единая точка подключения плагинов в main
      (tools.files, tools.memory через mcp_client, shortcuts, goals)
      TODO - перенести try в agent.handle в main()
+ Ф6. try бэкенд-ошибок перенесён из main() в agent.handle
+ Ф7. shortcuts как данные (shortcuts.json); REPL читает словарь
+ Ф8. перенесён в Техдолг как Д6: Backend-интерфейс заблокирован вторым бэкендом,
      не недоделан (Рефакторинг #1 больше не держит незакрытых пунктов)
+ Правило: один шаг = один коммит, ./tests/run_test_tools.sh зелёный до и после
+ Долг: переименовать _sbx_* в публичные имена тестов после Ф2


### Ф0-замечание: публичное API ph.py (заморозка)
- тула: run_write, run_read, run_list, run_delete, run_execute; clear_sandbox
- песочница: sandbox_path, sandbox_has, sandbox_exe_fresh, sandbox_content, sandbox_cpp_count
- петля: Agent(chat=, max_runs=, .handle, .trace, .context, .goals); Res(поля dataclass); Task(text, goals, budget)
- цели: Goal(describe, check, at); DEFAULT_GOALS; _g_note_cited
- модель: trim(history, real_used); BUILD_RECIPES, RUN_RECIPES
- плагины: TOOL_SPECS, RUNNERS (расширяемые — контракт connect_*), make_tools
- cfg: home, max_sentence, tool_sweep_limit, max_runs, system_prompt (и остальные поля — читаются по месту)
- schema trace-записи: {name, ok, target, error} + result (vault-тулы)

## TOCR (tocr)
+ Ядро: core.py (метрика E = M·f(n)², поиск n*), store (YAML-карточки),
  runner (subprocess-адаптер, чек R: stdout_exact / returncode / file_exists)
+ CLI: rank / crossover / run / audit; карточки examples/hello.yaml, sync.yaml
+ Эталон воспроизведён на реальной лабе: rank 150/1502.4/3e9 (n=1000),
  crossover n*=2.831, свёртка останавливается на первой карте; test_hello.py зелёный
+ ФТ1 HarnessRunner — мост тулов py-harness под Runner
      + адаптер: exec_card + check, двойной контракт execute (source: собрать
      и запустить исходник; cmd: готовая shell-команда), subprocess-резерв
      + песочница по умолчанию: без cwd -> tempfile.mkdtemp, cleanup() в
      finally, правило 'кто создал — тот и убрал'
      + hello-harness.yaml: TOCR-карты на тулах py-harness (direct + fix-loop)
      + test_tocr.py: свёртка на первой карте, KeyError как контракт,
      parse_report, очистка песочниц в finally
      + run_test_tocr.sh: инвариант no sandbox leak (счётчик до/после)
      + python src/tocr_harness.py зелёная
+ ФT3 (частично). Подмена python3 → sys.executable: сделана в адаптере
      (HarnessRunner._run_local); в ядре runner.py ещё TODO
- ФT2. Предупреждение «mass-ключ без веса» (молчаливая нормализация маскирует опечатку)
- ФT4. precondition для a priori-карт (file_exists) — пропуск без запуска
- ФT5. Свёртка агента: tocr rank перед прогоном задачи (hello world на lfm3:1.7b)
- ФT6. Телеметрия массы: HarnessRunner собирает фактическую стоимость
      прогона карты (шаги, время, tool-отчёты, LLM eval_count) → mass_auto
      телеметрии массы артефакты надо собирать в cfg.home, а не в runner.cwd.
- ФT7. Оценка f(n) по измерениям: два прогона при n1/n2 → класс роста
+ Правило: пользователь задаёт только R — mass и f(n) измеряются системой
  (ФT6/ФT7); числа в YAML-примерах — эталон-приоры для тестов, не вход
+ ФT8. Песочница по умолчанию: HarnessRunner без cwd → tempfile.mkdtemp,
      cleanup() в finally; флаг --keep и вывод пути sandbox для отладки;
      .gitignore для опциональной проектной песочницы
+ Правило: один шаг = один коммит (как в Рефакторинге #1)
- (отложено) автосинтез карт, UI, БД — вторая итерация


## Техдолг (не обязательное, можно в любой момент)
+ Н0 Поддержка ключа cfg.error_tag
- Д1 Оформить вывод в консоль (черный фон — салатовые символы)
- Д2 Прощание на языке чата
- Д3 Самолечение stray '\' (реализация после LSP)
- Д4 Тул редактирование (edit)
- Д5 Тул оболочка (shell) - (whitelist/таймаут/sandbox) как отдельная сущность с массой; не смешивать с execute
- Д6 (отложено) Backend-интерфейс модели — при втором бэкенде
- Д7 Упорядочить тестирование (одна точка входа, шаги из бэклога в выводе)

## Крупный план
+ Базовый агентский цикл (agent-handle-step-finish)
+ Конфиги и инициализация (cfg, init)
+ Базовые тула (read, write, list, execute)
+ Прогрев модели (warmup)
+ Трасса размышлений (agent-trace)
+ Структура проекта в system prompt для всей петли
+ Рефакторинг — подключение фич в init (= Рефакторинг #1 выше)
