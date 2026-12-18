class Cfg:
    def __init__(self):
        self.endpoint             = "http://localhost:11434"
        # self.model                = "ornith-1.5:9b" 
        self.model                = "lfm3:1.7b" 
        self.home                 = "sandbox"
        self.role                 = "You are a fast and accurate coding assistant"
        self.user_tag             = ">"
        self.temperature          = 0.1
        self.repeat_penalty       = 1.1   # штраф за повторы: гасит дубли докладов
        self.num_ctx              = 4096
        self.max_sentence         = 256
        self.ctx_budget           = 0.6
        self.keep_alive           = -1    # -1 хранить модель в VRAM подольше
        self.thinking             = False
        self.warmup               = True   # прогрев модели при старте
        self.max_runs             = 8
        self.tool_sweep_limit     = 512    # сброс большИх отчетов из контекста
        self.memory_tools         = True   # тулы базы знаний (search/read_note/write_note)
        self.memory_script        = "memory/mcp_server.py"  # относительно src/ (рядом с ph.py)
        self.memory_vault         = "vaults/test"           # относительно cwd запуска (корень репо)
        self.memory_out           = "vaults/session_out"    # выходной vault для write_note

        self.timeouts = {
            "run":                10,    # запуск программы
            "build":              30,    # компиляция (медленнее запуска)
            "chat":               120,   # холодный старт + генерация
        }
        self.debug_show = {
            "response_raw":       True,
            "thinking":           True,
            "done":               True,
            "happy_kitty":        True    # довольный котенок когда задача done
        }
        self.startup_actions = {
            "clear_console":      False,
            "clear_sandbox":      True,
            "show_config":        True,
            "show_backend":       True,
            "show_system_prompt": True,
        }
        self.user_language        = "russian (русский)"
        self.code_stack           = "c++"
        self.error_tag            = "error"
        self.exit_commands        = ("", "exit", "quit", "bye", "q", "e")

        # не входящие в cfg.json:
        self.mcp                  = None # McpBridge, создаётся в connect_memory()
        self.args                 = None
        self.capabilities         = None # model capabilities
        self.system_prompt        = None

cfg = Cfg() # single entity