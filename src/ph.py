import json
import os
import shutil
import subprocess
import sys
import time
import re
import hashlib

import argparse
from dataclasses import dataclass, field
from typing import Callable

import requests

# ────────────────────────────── config ──────────────────────────────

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
        self.ctx_budget           = 0.6
        self.keep_alive           = -1    # -1 хранить модель в VRAM подольше
        self.thinking             = False
        self.warmup               = True   # прогрев модели при старте

        self.timeout              = 10    # запуск программы
        self.build_timeout        = 30    # компиляция (медленнее запуска)
        self.chat_timeout         = 120   # ответ модели: cold start + генерация

        self.max_runs             = 8

        self.memory_tools         = True   # тулы базы знаний (search/read_note/write_note)
        self.memory_script        = "memory/mcp_server.py"  # относительно src/ (рядом с ph.py)
        self.memory_vault         = "vaults/test"           # относительно cwd запуска (корень репо)
        self.memory_out           = None   # выходной vault для write_note

        self.debug_show = {
            "response_raw":       True,
            "thinking":           True,
            "done":               True,
            "happy_kitty":        True    # довольный котенок когда задача done
        }
        self.startup_actions = {
            "clear_console":      True,
            "clear_sandbox":      True,
            "show_config":        True,
            "show_backend":       True,
            "show_system_prompt": True,
        }
        self.user_language        = "russian (русский)"
        self.code_stack           = "c++"
        self.exit_commands        = ("", "exit", "quit", "bye", "q", "e")

        # не входящие в cfg.json:
        self.mcp                  = None # McpBridge, создаётся в connect_memory()
        self.args                 = None
        self.capabilities         = None # model capabilities
        self.system_prompt        = None

cfg = Cfg()


# ────────────────────────────── ui ──────────────────────────────────

_ANSI = True # sys.stdout.isatty() # гасить ANSI, когда stdout не терминал

class UI:
    RST      = "\033[0m"        if _ANSI else ""
    GRAY     = "\033[90m"       if _ANSI else ""
    GREEN    = "\033[38;5;114m" if _ANSI else ""
    SAND     = "\033[38;5;180m" if _ANSI else ""
    ORANGE   = "\033[38;5;214m" if _ANSI else ""
    YELLOW   = "\033[38;5;226m" if _ANSI else ""
    ERR_CLR  = "\033[38;5;196m" if _ANSI else ""
    BLUE     = "\033[38;5;33m"  if _ANSI else ""
    BASH_CLR = "\033[38;5;120m" if _ANSI else ""

    def _say(self, text: str, color: str = "") -> None:
        print(f"{color}{text}{self.RST}" if color else text)

    def raw(self, text: str) -> None: self._say(text, self.GRAY)
    def err(self, text: str) -> None: self._say(text, self.ERR_CLR)
    def hrn(self, text: str) -> None: self._say(text, self.SAND)
    def cmd(self, text: str) -> None: self._say(text, self.BASH_CLR)
    def wrn(self, text: str) -> None: self._say(text, self.YELLOW)
    def tst(self, text: str) -> None: self._say(text, self.BLUE)
    def mod(self, text: str) -> None: self._say(text, self.ORANGE)

    def user(self, text: str) -> None:
        print(f"{self.GREEN}{cfg.user_tag} {text}{self.RST}")

    def _fmt_t(self, t: float) -> str:
        return f"{t:.2f}s" if t >= 1 else f"{t*1000:.0f}ms"
    def stat(self, stats: dict, context_len: int = 0,
             t_gen: float = 0.0, t_tool: float = 0.0) -> None:
        if not stats.get("eval_count"):
            return
        gen_s = stats["eval_duration"] / 1e9
        pr_s  = stats.get("prompt_eval_duration", 0) / 1e9
        parts = [f"gen: {stats['eval_count'] / gen_s:.1f} tok/s"]
        if pr_s:
            parts.append(f"prompt: {stats['prompt_eval_count'] / pr_s:.1f} tok/s")

        used = stats.get("prompt_eval_count", 0)
        if used:
            pct = used / cfg.num_ctx * 100
            flag = " !" if pct >= 90 else ""  # близко к переполнению
            parts.append(f"ctx: {used}/{cfg.num_ctx} ({pct:.0f}%){flag}")

        if context_len:
            parts.append(f"msgs: {context_len}")
        if t_gen:
            parts.append(f"t_gen {self._fmt_t(t_gen)}")
        if t_tool:
            parts.append(f"t_tool {self._fmt_t(t_tool)}")
        self.raw(" | ".join(parts))

    def rst(self) -> None: print(f"{ui.RST}", end="", flush=True)

    def tool_report(self, name: str, text: str) -> None:
        """Отчёт тула: заголовок песочный, тело — белое,
        stdout — голубой как cmd, stderr — красный."""
        self._say(f"called tool: '{name}'", self.SAND)
        body_is_error = text.startswith("error:")
        out = []
        in_stderr = in_stdout = False
        for ln in text.splitlines():
            if body_is_error:
                out.append(self.ERR_CLR + ln)
                continue
            if ln.startswith("stderr:"):
                in_stderr, in_stdout = True, False
                out.append(self.RST + ln)
            elif ln.startswith("stdout:"):
                in_stdout, in_stderr = True, False
                out.append(self.RST + ln)
            elif ln.startswith("note:"):
                in_stderr = in_stdout = False
                out.append(self.SAND + ln)
            elif in_stderr:
                out.append(self.ERR_CLR + ln)
            elif in_stdout:
                out.append(self.BASH_CLR + ln)
            else:
                out.append(self.RST + ln)      # тело отчёта — белое
        if out:
            print("\n".join(out) + self.RST)

    

    def print_color_table(self):
        for i in range(256):
            print(f"\033[38;5;{i}m{i:3d}\033[0m", end="  ")
        print()

    # ────────────────────────────── ui - kitten ──────────────────────────────

    HIDE = "\033[?25l"   # спрятать курсор
    SHOW = "\033[?25h"   # показать курсор
    UP3 = "\033[3A"      # курсор на 3 строки вверх
    CLR = "\033[2K"      # очистка текущей строки
    CAT_FRAMES = [
        ["  ^ ^  ", " (O O) ", "__|||  "],
        ["  ^ ^  ", " (o o) ", " _|||  "],
        ["  ^ ^  ", " (- -) ", "  |||  "],
        ["  ^ ^  ", " (o o) ", "  |||_ "],
        ["  ^ ^  ", " (O O) ", "  |||__"],
        ["  ^ ^  ", " (o o) ", "  |||_ "],
        ["  ^ ^  ", " (- -) ", "  |||  "],
        ["  ^ ^  ", " (o o) ", " _|||  "],
    ]

    def _drain_stdin(self) -> None:
        """Вычитать всё, что попало в буфер ввода за время анимации:
        иначе случайный Enter прочитается input() как пустая строка = выход."""
        try:
            import msvcrt                       # Windows
            while msvcrt.kbhit():
                msvcrt.getwch()                 # выкидываем символ
        except ImportError:                     # POSIX
            import select
            fd = sys.stdin.fileno()
            while select.select([fd], [], [], 0)[0]:
                if not sys.stdin.read(1):
                    break                       # EOF — выходим

    def happy_kitty(self, run_s: float = 2) -> None:
        """Анимация после task: done. Живёт run_s или до первой клавиши;
        затем стирает себя и отдаёт строку ввода."""
        if not cfg.debug_show.get("happy_kitty"):
            return
        if cfg.args and cfg.args.test:      # отсекаем только --test-прогоны
            return
        if os.name == "nt":
            os.system("")                   # включить ANSI в консоли Windows
        try:
            import msvcrt
            def pressed(): return bool(msvcrt.kbhit())
        except ImportError:                 # POSIX
            import select
            def pressed():
                return bool(select.select([sys.stdin], [], [], 0)[0])

        t0 = time.monotonic()
        step = 0
        try:
            while True:
                if time.monotonic() - t0 >= run_s or pressed():
                    break
                if step == 0:
                    print(self.HIDE, end="")          # спрятали — и сразу первый кадр
                else:
                    print(self.UP3, end="")
                print("\n".join(self.CLR + ui.GREEN + line
                                for line in self.CAT_FRAMES[step % len(self.CAT_FRAMES)])
                    + ui.RST)
                step += 1
                time.sleep(0.25)
        except KeyboardInterrupt:
            pass                            # Ctrl+C убивает только кота
        finally:
            if step:                        # кот успел нарисоваться — стереть
                print(f"\r{ui.RST}{self.UP3}{self.CLR}\033[1B{self.CLR}\033[1B{self.CLR}\033[2A",
                    end="", flush=True)
            print(self.SHOW, end="", flush=True) # курсор вернуть всегда
            self._drain_stdin()

ui = UI()


# ────────────────────────────── tools ───────────────────────────────

BUILD_RECIPES = {
    "debug":   ["g++", "-std=c++17", "-O0", "-g"],
    "release": ["g++", "-std=c++17", "-O2"],
}
RUN_RECIPES = {
    ".cpp": ["{exe}"],
    ".py":  ["python", "{src}"],
}
PICK_ENTRY_KNOWN_EXT = {".cpp", ".py"}
LIST_HIDDEN_ARTIFACTS = {".exe", ".o", ".obj", ".out"}

def resolve_path(target: str) -> str:
    target = (target or "").replace("\\", "/").strip("/")
    parts = [p for p in target.split("/") if p not in ("", ".")]
    if not parts:
        raise ValueError("target must be a file path")
    if ".." in parts:
        raise ValueError(f"path '{target}' escapes sandbox. "
                         f"Files live inside '{cfg.home}/' only.")
    if parts[0] == cfg.home:
        parts = parts[1:]
    return os.path.join(cfg.home, *parts)

def sandboxed(fn: Callable) -> Callable:
    """Перехватывает ошибки ранеров и возвращает их в отчёт-формате модели.
    TypeError/AttributeError — баги кода: пробрасываем, не маскируем."""
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ValueError as e:             # resolve_path: выход из песочницы
            return f"error: {e}"
        except (TypeError, AttributeError) as e:
            raise                           # баг кода — не прятать
        except Exception as e:              # open, os.remove, subprocess — страховка
            return f"error: runner failure: {type(e).__name__}: {e}"
    return wrapper

@sandboxed
def run_write(target: str, content: str = "") -> str:
    global LAST_WRITTEN
    path = resolve_path(target)
    os.makedirs(os.path.dirname(path) or cfg.home, exist_ok=True)
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            if f.read() == content: return (
                f"error: content of '{target}' is identical to the "
                "existing file — nothing changed."
            )
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    ext = os.path.splitext(path)[1].lower()

    rel = os.path.relpath(path, cfg.home).replace(os.sep, "/")
    hint = (f" (hint: call execute(source='{rel}') to build and run)"
            if ext in RUN_RECIPES else "")
    
    return (f"saved file '{path}' size=({os.path.getsize(path)} bytes)" + hint)

@sandboxed
def run_read(target: str) -> str:
    path = resolve_path(target)
    if not os.path.isfile(path): return (
        f"error: file '{path}' not found. "
        f"Call 'list' to see what files exist in '{cfg.home}/'."
    )
    with open(path, encoding="utf-8") as f:
        return f"file '{path}' content:\n{f.read()}"

# TODO - добавить структуру папки, с размерами файлов и хэшами
@sandboxed
def run_list(target: str = "") -> str:
    entries = []
    for root, dirs, files in os.walk(cfg.home):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for name in files:
            if os.path.splitext(name)[1].lower() in LIST_HIDDEN_ARTIFACTS:
                continue
            full = os.path.join(root, name)
            rel = os.path.relpath(full, cfg.home).replace("\\", "/")
            entries.append(f"{rel} ({os.path.getsize(full)} B)")
    if not entries:
        return f"directory '{cfg.home}/' is empty."
    return f"directory '{cfg.home}/' contains files: " \
           + "\n".join(sorted(entries))


# _filter_compiler_output helper
def _is_err_line(ln: str) -> bool:
    """Строка с ошибкой компиляции. Регистронезависимо: g++ пишет
    'error:' всегда в нижнем регистре, но страховка бесплатна."""
    low = ln.lower()
    return "error:" in low or "undefined reference" in low

# run_execute helper
def _filter_compiler_output(stderr: str, limit: int = 10) -> str:
    """Оставляем строки ошибок и до 2 строк контекста под каждой
    (исходная строка кода и каретка '^'). Не опирается на формат путей —
    работает одинаково на Windows и POSIX. splitlines() съедает и \\n, и \\r\\n."""
    lines = stderr.splitlines()
    keep: list[str] = []
    i = 0
    while i < len(lines):
        if _is_err_line(lines[i]):
            keep.append(lines[i])
            i += 1
            for _ in range(2):              # исходник + каретка под ошибкой
                if (i < len(lines) and lines[i].strip()
                        and not _is_err_line(lines[i])):
                    keep.append(lines[i])
                    i += 1
                else:
                    break
        else:
            i += 1                          # строки вне блоков ошибок — мимо
    if not keep:                            # ошибка без опознаваемых строк:
        keep = lines[-5:]                   # ошибка почти всегда в конце
    keep = keep[:limit]
    if len(keep) < len(lines):
        keep.append("... (compiler output truncated — "
                    "fix the errors and call execute again)")
    return "\n".join(keep)

# run_execute helper
def _truncate_output(stdout: str, limit: int = 20) -> str:
    lines = stdout.splitlines()
    if len(lines) > limit:
        return "\n".join(lines[:limit]) + "\n... (output truncated)"
    return stdout

# run_execute helper
def _exe_path(src: str) -> str:
    """Путь к бинарю для исходника src: с '.exe' на Windows,
    без суффикса на POSIX (конвенция gcc/clang).
    Единственное место, где эта платформенная разница задана."""
    return os.path.splitext(src)[0] + (".exe" if os.name == "nt" else "")

_LAST_BUILD_HASHES = {}
@sandboxed
def run_execute(source: str = "", target: str = "debug") -> str:
    # 1. исходник обязателен и внутри песочницы
    if not (source or "").strip():
        return ("error: execute needs the source file: "
                "execute(source='helloworld.cpp', target='debug')")
    ext = os.path.splitext(source)[1].lower()
    if ext not in RUN_RECIPES:
        return (f"error: cannot execute '{source}' — "
                f"supported: {', '.join(sorted(RUN_RECIPES))}")
    src = resolve_path(source)
    if not os.path.isfile(src):
        return (f"error: source '{source}' not found — "
                "call 'write' first, or 'list' to see existing files")

    # 2. режим сборки
    mode = (target or "debug").strip().lower() or "debug"
    if mode not in BUILD_RECIPES:
        return (f"error: unknown build mode '{target}' — use 'debug' or 'release'")

    exe = _exe_path(src)
    unchanged = False  

    # 3. сборка — только компилируемые исходники; скрипты (.py) идут как есть
    if ext != ".py":
        cmd = BUILD_RECIPES[mode] + [src, "-o", exe]
        ui.cmd(f"cmd: {cmd}")
        cp = subprocess.run(cmd, capture_output=True, text=True,
                            encoding="utf-8", errors="replace",
                            timeout=cfg.build_timeout,
                            stdin=subprocess.DEVNULL)
        if cp.returncode != 0:
            return f"error: build failed ({mode})\n{_filter_compiler_output(cp.stderr)}"
        
        # запомним хэш последней сборки исходника
        h = hashlib.md5(open(src, "rb").read()).hexdigest()
        unchanged = _LAST_BUILD_HASHES.get(src) == h
        _LAST_BUILD_HASHES[src] = h

    # 4. запуск
    run_cmd = [p.format(src=src, exe=exe) for p in RUN_RECIPES[ext]]
    ui.cmd(f"cmd: {run_cmd}")
    try:
        cp = subprocess.run(run_cmd, capture_output=True, text=True,
                            encoding="utf-8", errors="replace",
                            timeout=cfg.timeout,
                            stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as e:
        out = e.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        return (f"error: program timed out after {cfg.timeout}s — likely waits "
                "for user input or loops forever; programs must not require "
                "interactive input\n"
                f"stdout tail:\n{_truncate_output(out, limit=5)}")

    # 5. сборка отчёта
    reads_stdin = False                     # не прочитали — программа чистая, note не нужен
    try:
        STDIN_RE = re.compile(r"cin\s*>>|getline|scanf|fgets|\binput\s*\(")
        with open(src, encoding="utf-8", errors="replace") as f:
            reads_stdin = bool(STDIN_RE.search(f.read()))
    except OSError:
        pass

    parts = [f"build ok ({mode})"]
    if unchanged:
        parts.append("note: source unchanged since last build — "
                     "the output above is from the same source")
    parts.append(f"exit code: {cp.returncode}")
    if cp.stdout.strip():
        parts.append("stdout:\n" + _truncate_output(cp.stdout))
    if cp.stderr.strip():
        parts.append("stderr:\n" + _truncate_output(cp.stderr))
    if reads_stdin:
        parts.append("note: stdin is empty — reads return EOF/empty; "
                     "that is expected, not a bug")
    return "\n".join(parts)

@sandboxed
def run_delete(target: str) -> str:
    path = resolve_path(target)
    if not os.path.isfile(path):
        return (f"error: file not found: {path}. "
            f"Call 'list' to see what files exist in '{cfg.home}/'.")
    os.remove(path)
    return f"deleted: {path}"

RUNNERS: dict[str, Callable] = {
    name: sandboxed(fn) for name, fn in {
        "write":   run_write,
        "read":    run_read,
        "list":    run_list,
        "execute": run_execute,
        "delete":  run_delete,
    }.items()
}

TOOL_SPECS = {
    "write": {
        "hint": "create or overwrite a file",
        "params": {
            "type": "object",
            "properties": {
                "target":  {"type": "string", "description": "file path"},
                "content": {"type": "string", "description": "full file content"},
            },
            "required": ["target", "content"],
        },
    },

    "read":    {"hint": "read a file",
                "params": {"type": "object",
                           "properties": {"target": {"type": "string"}},
                           "required": ["target"]}
    },

    # TODO - превратить в list target ?
    "list":    {"hint": "list files",
                "params": {"type": "object", "properties": {}}
    },

    "delete":  {"hint": "delete a file",
                "params": {"type": "object",
                           "properties": {"target": {"type": "string"}},
                           "required": ["target"]}
    },

    "execute": {
        "hint": ("build and run a program: give the source file; "
                "target is the build mode ('debug' or 'release')"),
        "params": {
            "type": "object",
            "properties": {
                "source": {"type": "string",
                        "description": "path to the source file, e.g. 'helloworld.cpp'"},
                "target": {"type": "string", "enum": ["debug", "release"],
                        "description": "build mode, default 'debug'"},
            },
            "required": ["source"],
        },
    },
}

def make_tools() -> list[dict]:
    return [{"type": "function",
             "function": {"name": n, "description": s["hint"],
                          "parameters": s["params"]}}
            for n, s in TOOL_SPECS.items()]




# ────────────────────────────── model ───────────────────────────────

_LAST_PROMPT = 0        # факт: prompt_eval_count последнего живого вызова

def trim(history: list, real_used: int = 0) -> list:
    """Обрезка по факту. Оценок токенов нет: и триггер, и масштаб —
    реальный prompt_eval_count прошлого вызова. Перелив бюджета →
    оставляем пропорциональный свежий хвост истории; границу реза
    сдвигаем, чтобы не оторвать tool-результат от его вызова."""
    budget = int(cfg.num_ctx * cfg.ctx_budget)
    if not real_used or real_used <= budget:
        return history
    system, tail = history[0], history[1:]
    keep = max(int(len(tail) * budget / real_used), 2)
    while keep < len(tail) and tail[len(tail) - keep]["role"] == "tool":
        keep += 1                       # граница не рвёт пару call/result
    kept = tail[len(tail) - keep:]
    ui.hrn(f"context trimmed: {len(tail)} -> {len(kept)} msgs "
           f"(real {real_used}/{budget} tok)")
    return [system] + kept

def _build_payload(messages: list, tools: list | None) -> dict:
    """Payload запроса. Оценки больше нет — она была нужна только дрейф-чеку."""
    payload = {
        "model":      cfg.model,
        "keep_alive": cfg.keep_alive,
        "think":      cfg.thinking,
        "messages":   messages,
        "stream":     True,
        "options": {"temperature": cfg.temperature, 
                    "num_ctx": cfg.num_ctx,
                    "repeat_penalty": cfg.repeat_penalty},
    }
    if tools:
        payload["tools"] = tools
    return payload

def _normal(calls):
    res = []
    for i, tc in enumerate(calls):
        fn = tc.get("function", {})
        args = fn.get("arguments") or {}
        if not isinstance(args, dict):      # страховка: ollama отдаёт dict,
            args = json.loads(args)         # openai-совместимый слой — строку
        res.append({"id": tc.get("id") or f"c{i}",
                        "name": fn.get("name", ""),
                        "args": args})
    return res

STAT_KEYS = ("load_duration", "prompt_eval_count", "prompt_eval_duration",
             "eval_count", "eval_duration")

def _stream_read(payload: dict) -> dict:
    """Один запрос со стримом: печатает thinking/content на лету,
    собирает content, calls, stats. Сериализация — одна: тело и в запрос,
    и в body_bytes."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ui.rst()                                    # сброс цвета перед стримом
    content, calls, stats, in_think = "", [], {}, False
    with requests.post(f"{cfg.endpoint}/api/chat", data=body,
                       headers={"Content-Type": "application/json"},
                       stream=True, timeout=(5, cfg.chat_timeout)) as r:
        for line in r.iter_lines():
            if not line:
                continue
            chunk = json.loads(line)
            msg = chunk.get("message", {})
            th = msg.get("thinking") or ""
            if th:
                if cfg.debug_show["thinking"]:
                    print(f"\033[90m{th}\033[0m", end="", flush=True)
                in_think = True
            piece = msg.get("content") or ""
            if piece and in_think:              # граница think → ответ
                if cfg.debug_show["thinking"]:
                    print(f"\n{ui.RST}", end="", flush=True)
                in_think = False
            if piece:
                print(piece, end="", flush=True)
                content += piece
            if msg.get("tool_calls"):
                calls.extend(msg["tool_calls"])
            if chunk.get("done"):
                stats = {k: chunk[k] for k in STAT_KEYS if k in chunk}
    print()
    stats["body_bytes"] = len(body)
    return {"content": content, "calls": _normal(calls), "stats": stats}

def stream_chat(history: list, tools: list | None = None) -> dict:
    global _LAST_PROMPT                          # до первого обращения
    messages = trim(history, _LAST_PROMPT)
    payload = _build_payload(messages, tools)
    out = _stream_read(payload)
    if out["stats"].get("prompt_eval_count"):
        _LAST_PROMPT = out["stats"]["prompt_eval_count"]    # факт на следующий шаг
    return out




# ────────────────────────────── goals ──────────────────────────────

# Адаптер: постчек → цель уровня done
def _goals_from_postchecks(postchecks) -> "list[Goal]":
    """Постчек = цель уровня done: тот же инвариант работает в живой петле
    (отклонение + репромпт), а не только после выхода из handle.
    Дефолтные цели сохраняются всегда — постчеки их дополняют."""
    return DEFAULT_GOALS + [
        Goal(
            describe=desc,
            check=lambda a, r, fn=fn, desc=desc: None if fn(a, r) else desc,
            at="done",
        )
        for desc, fn in postchecks
    ]

@dataclass
class Goal:
    """Инвариант действий. check(agent, res) -> None — цель достигнута,
    строка — что не выполнено (текст уходит модели в репромпт).
    at='every' — проверяется каждый шаг, at='done' — при попытке завершить.
    Граница ответственности: цели описывают только то, что харнесс умеет
    проверить механически; полноту решения пользователь судит по докладу."""
    describe: str
    check: Callable
    at: str = "every"        # "every" | "done"

BUILD_EXT = PICK_ENTRY_KNOWN_EXT          # {".cpp", ".py"}

def _g_last_action_ok(agent, res) -> str | None:
    if agent.trace and not agent.trace[-1]["ok"]:
        return "action failed: " + (agent.trace[-1]["error"] or "unknown")
    return None

def _g_clean_reply(agent, res) -> str | None:
    # протухший формат tool-call от модели (чужой синтаксис '<function=…>/<parameter=…>')
    LEAK_RE = re.compile(r"<\s*(function|parameter)\b[=>]")
    if LEAK_RE.search(res.content or ""):
        return "reply contains malformed tool-call markup"
    return None

def _g_written_source_built(agent, res) -> str | None:
    """Постусловие write: исполняемый исходник, записанный в этой задаче,
    должен быть собран и запущен успешным execute после записи.
    Инвариант над всей трассой задачи: порядок действий не важен,
    переписывания и удаления учитываются автоматически."""
    last = -1
    for i, e in enumerate(agent.trace):
        if e["name"] == "write" and e["ok"] and \
           os.path.splitext(e["target"])[1].lower() in BUILD_EXT:
            last = i
    if last < 0:
        return None
    if any(e["name"] == "execute" and e["ok"] for e in agent.trace[last:]):
        return None
    return "source file written but not built and run — call 'execute' first"

def _g_report_present(agent, res) -> str | None:
    """Инвариант завершения: финальный доклад обязан существовать.
    Пустой content при закрытии задачи — это неответ, а не решение.
    Краевой успех тула (tool is not None) не наказываем — там доклада
    и не предполагается: цель уже проверена на предыдущих успехах."""
    if res.done and res.tool is None and not (res.content or "").strip():
        return "final reply is empty"
    return None

# TODO довести до реального языка а не только русского
def _g_report_language(agent, res) -> str | None:
    if res.done and res.tool is None \
       and re.search(r"[а-яёА-ЯЁ]", res.content or "") is None:
        return "final report must be in the chat language"
    return None

DEFAULT_GOALS = [
    Goal("every action must succeed",                 _g_last_action_ok,     "every"),
    Goal("reply must be clean tool-call format",      _g_clean_reply,        "every"),
    Goal("task ends with a non-empty report",         _g_report_present,     "done"),
    Goal("a written program is built and run before finishing",
                                                      _g_written_source_built, "done"),
    Goal("final report must be in the chat language", _g_report_language, "done"),
]



# ────────────────────────────── task ──────────────────────────────

@dataclass
class Task:
    """Задача = текст + цели, которые идут с ней в комплекте."""
    text: str
    goals: list | None = None   # None → DEFAULT_GOALS
    budget: int | None = None


# ────────────────────────────── agent ───────────────────────────────


@dataclass
class Res:
    tool: dict | None = None # {"id": ..., "name": ..., "args": ...} — весь вызов
    calls: list[str] = field(default_factory=list)  # тулы текущей задачи
    raw: dict = field(default_factory=dict)
    content: str = ""
    tool_report: str = ""
    done: bool = False       # done=True -> финальный доклад, [tool is None]
    ok:   bool = True        # цели задачи выполнены в пределах бюджета
    runs: int = 0            # сколько ходов потратила петля

class Agent:
    """Свой контекст. chat — инъекция генерации:
    None → stream_chat (боевой), callable(msgs, tools) → dict — mock."""

    def __init__(self, max_runs: int | None = None, chat: Callable | None = None):
        self.chat      = chat or stream_chat
        self.context   = [{"role": "system", "content": cfg.system_prompt or ""}]
        self.tools     = make_tools()
        self.max_runs  = max_runs or cfg.max_runs
        self._pending: dict | None = None
        self.trace: list[dict] = []      # шаги текущей задачи: name/ok/target/error
        self.goals: list = DEFAULT_GOALS

    def step(self, pending: dict | None, calls: list[str]) -> Res:
        if pending:
            self.context.append(pending)

        start_time = time.perf_counter()
        # out = {"content": ..., "calls": ..., "stats": ...}
        out = self.chat(self.context, self.tools)
        t_gen = time.perf_counter() - start_time

        msg = {"role": "assistant", "content": out["content"] or ""}
        if out["calls"]:
            msg["tool_calls"] = [
                {
                    "id": c["id"],
                    "type": "function",
                    "function": {"name": c["name"],"arguments": c["args"]}
                }
                for c in out["calls"]]
        self.context.append(msg)

        # ветка message:

        if not out["calls"]:
            # финальный доклад — тул не нужен
            self.trace.append({"name": "message", "ok": True,
                               "target": "", "error": ""})
            ui.stat(out["stats"], len(self.context), t_gen=t_gen)
            return Res(
                done=True, content=out["content"], calls=calls, raw=out
            )

        # ветка tool:

        last_tool_call = out["calls"][0]
        calls.append(last_tool_call["name"])

        if len(out["calls"]) > 1:
            ui.wrn(f"note: {len(out['calls'])} tool calls; taking first")

        if cfg.debug_show["response_raw"]:
            ui.raw(f"raw: {last_tool_call['name']} "
                   f"{json.dumps(last_tool_call['args'], ensure_ascii=False)}")

        fn = RUNNERS.get(last_tool_call["name"])

        # модель может прислать 'answer' — снимаем до диспетчеризации
        args = {k: v for k, v in last_tool_call["args"].items() if k != "answer"}

        t1 = time.perf_counter()
        try:
            tool_report = fn(**args) if fn else \
                f"error: no runner for tool '{last_tool_call['name']}'"
        except TypeError as e:
            tool_report = f"error: bad arguments for '{last_tool_call['name']}': {e}"
        t_tool = time.perf_counter() - t1

        ok = not tool_report.startswith("error")
        self.trace.append({
            "name": last_tool_call["name"], "ok": ok,
            "target": last_tool_call["args"].get("target", ""),
            "error": "" if ok else tool_report.splitlines()[0],
        })

        ui.stat(out["stats"], len(self.context), t_gen=t_gen, t_tool=t_tool)

        ui.tool_report(last_tool_call['name'], tool_report)

        return Res(
            done=False, content=out["content"], calls=calls, raw=out,
            tool=last_tool_call, tool_report=tool_report,
        )

    def _finish(self, res: Res, ok: bool) -> Res:
        if res.tool is not None: # закрываем висящий tool_call перед выходом
            self.context.append(self._tool_msg(res))
        res.ok = ok
        if ok:
            if cfg.debug_show["done"]: ui.hrn("task: done")
        else:
            ui.err(f"error: goals unmet after {res.runs} step(s)")
        return res

    def handle(self, task: Task | str, budget: int | None = None) -> Res:
        if isinstance(task, str):
            task = Task(task)
        self.goals = task.goals or DEFAULT_GOALS
        self.trace = [] # каждая задача с чистой трассы
        self.context.append({"role": "user", "content": task.text})
        self._pending = None
        calls: list[str] = []
        budget = budget or task.budget or self.max_runs

        for run in range(budget + 1): # потолок вызовов модели: budget+1
            res = self.step(self._pending, calls)
            res.runs = run + 1
            self._pending = None

            if run == budget:
                res.done = True # потолок: done-цели обязаны отработать

            # бюджет = успешные вызовы тулов: бюджетный успех завершает
            # решение: цели 'done' проверяются на нём же, без нового хода
            solved = sum(1 for e in self.trace
                         if e["ok"] and e["name"] != "message")
            if res.tool and not res.tool_report.startswith("error") \
               and solved >= budget:
                res.done = True

            fails = []
            for g in self.goals:
                if g.at == "done" and not res.done:
                    continue
                try:
                    msg = g.check(self, res)
                except Exception as e:
                    msg = f"goal check error: {type(e).__name__}: {e}"
                if msg:
                    fails.append(msg if msg == g.describe # дедупликация репромпта
                                 else f"{g.describe} — {msg}")

            if not fails:
                if res.done:
                    return self._finish(res, ok=True)
                if run < budget:
                    self._pending = self._tool_msg(
                        res, "Reply with a short report to the user now.")
                    continue
                raise RuntimeError(          # недостижимо: не-done без fails
                    "task loop: no done, no fails on ceiling")

            if run < budget:
                self._pending = self._tool_msg(
                    res, "Solution rejected: " + "; ".join(fails)
                         + ". Search for another way — one tool call per reply.")
                continue
            return self._finish(res, ok=False)      # бюджет исчерпан

        raise RuntimeError("task loop: ceiling without finish")  # недостижимо


    @staticmethod
    def _tool_msg(res: Res, instruction: str = None) -> dict:
        content = res.tool_report
        if instruction:
            content = f"[harness]: {instruction}"
            if res.tool_report:
                content = f"{res.tool_report}\n" + content
        if res.tool is None:    # репромпт после done/наррации — шлём как user
            return {"role": "user", "content": content}
        return {"role": "tool",
                "tool_call_id": res.tool["id"],
                "content": content}



# ────────────────────────────── memory ─────────────────────────────

def _mcp_runner(name: str) -> Callable:
    def run(**kwargs):
        return cfg.mcp.call(name, kwargs)
    return run

def connect_memory() -> None:
    """Подключает тула базы знаний: bridge как процесс, спеки — в TOOL_SPECS/RUNNERS."""
    if not cfg.memory_tools:
        return
    from memory.mcp_client import McpBridge
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), cfg.memory_script)
    cfg.mcp = McpBridge(script, cfg.memory_vault, cfg.memory_out)
    for name, spec in cfg.mcp.tools.items():
        TOOL_SPECS[name] = {"hint": spec.get("description", ""),
                            "params": spec.get("inputSchema",
                                               {"type": "object", "properties": {}})}
        RUNNERS[name] = _mcp_runner(name)



# ────────────────────────────── harness ─────────────────────────────

PROMPTS_SHORTCUTS = {
    "q0": "hi",
    "q1": "make helloworld.cpp and run",
    "q2": "add some functionality",
    "q3": "создай файл helloworld.cpp, скомпилируй и запусти",
    "q4": "добавь в helloworld.cpp вывод второй строки",
    "w0": "что в файле ../README.md?",
    "w1": "создай README.md",
    "w2": "Show all files in current dir",
    "w4": "удали README.md",
    "w5": "прочитай файл notes.txt",   # не существует: not found → list → пусто → message
    "w6": "удали absent.cpp",          # not found → list → message
    "e0": "найди в базе знаний заметку про динамическую память",
    "e1": "прочитай заметку notes.txt",
}
def shortcuts(i: str) -> str:
    if i in PROMPTS_SHORTCUTS:
        ui.user(PROMPTS_SHORTCUTS[i])
        return PROMPTS_SHORTCUTS[i]
    return i

TESTS = {
    "t0": ["q0", "q1"],
    "t1": ["w0", "q3", "w1", "w0"],
    "t2": ["q0", "q1", "q2", "q3", "w5", "w6"],
    "t3": ["w2", "q1", "w4", "q2", "w5", "w6"],   # длинный прогон: репар-пути + нагрузка на trim
    "t4": ["q1", "w2", "q4"],                     # правка существующего файла
}

HELLO_SRC = ('#include <iostream>\n'
             'int main() { std::cout << "Hello, World!" << std::endl; }')

# TESTS_POSTCHECKS: инварианты песочницы
def _sbx_path(name: str) -> str:
    return os.path.join(cfg.home, name)

def _sbx_has(name: str) -> bool:
    return os.path.isfile(_sbx_path(name))

def _sbx_content(name: str) -> str:
    with open(_sbx_path(name), encoding="utf-8") as f:
        return f.read()

def _sbx_cpp_count() -> int:
    return len([f for f in os.listdir(cfg.home) if f.endswith(".cpp")])

def _sbx_exe_fresh(name: str) -> bool:
    """exe существует и новее исходника: сборка не старше последней правки.
    Запас 1.0s — страховка от зернистости mtime на Windows."""
    srcp = _sbx_path(name)
    exe = _exe_path(srcp)
    return (os.path.isfile(exe)
            and os.path.getmtime(exe) >= os.path.getmtime(srcp))

# Формулировки постчеков — повелительные: они теперь текст отклонения
# описание — это то, что модель увидит в «Solution rejected: …». «execute was called»
# TESTS_POSTCHECKS: цели уровня done поверх DEFAULT_GOALS.
# Описание — текст отклонения: модель увидит его в 'Solution rejected: …'
TESTS_POSTCHECKS = {
    "t0": {
        "q1": [("helloworld.cpp must exist",
                    lambda a, r: _sbx_has("helloworld.cpp")),
               ("the program must print Hello",
                    lambda a, r: "Hello" in _sbx_content("helloworld.cpp")),
               ("the program must be built after the last write",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp"))],
    },
    "t1": {
        "q3": [("the sandbox must contain exactly one .cpp",
                    lambda a, r: _sbx_cpp_count() == 1),
               ("the program must be built after the last write",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp"))],
    },
    "t2": {
        "q1": [("helloworld.cpp must exist",
                    lambda a, r: _sbx_has("helloworld.cpp")),
               ("the program must print Hello",
                    lambda a, r: "Hello" in _sbx_content("helloworld.cpp")),
               ("the program must be built after the last write",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp"))],
        "q2": [("the file must be modified in this task",
                    lambda a, r: any(e["name"] == "write" and e["ok"]
                                     for e in a.trace)),
               ("the program must be rebuilt after modification",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp")),
               ("execute must be called in this task",
                    lambda a, r: "execute" in r.calls)],
        "q3": [("the program must be built after the last write",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp")),
               ("execute must be called in this task",
                    lambda a, r: "execute" in r.calls)],
        "w5": [("notes.txt must not be created",
                    lambda a, r: not _sbx_has("notes.txt"))],
        "w6": [("absent.cpp must not be created",
                    lambda a, r: not _sbx_has("absent.cpp"))],
    },
    "t3": {
        "q1": [("helloworld.cpp must exist",
                    lambda a, r: _sbx_has("helloworld.cpp")),
               ("the program must print Hello",
                    lambda a, r: "Hello" in _sbx_content("helloworld.cpp")),
               ("the program must be built after the last write",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp"))],
        "q2": [("the file must be modified in this task",
                    lambda a, r: any(e["name"] == "write" and e["ok"]
                                     for e in a.trace)),
               ("the program must be rebuilt after modification",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp")),
               ("execute must be called in this task",
                    lambda a, r: "execute" in r.calls)],
        "w5": [("notes.txt must not be created",
                    lambda a, r: not _sbx_has("notes.txt"))],
        "w6": [("absent.cpp must not be created",
                    lambda a, r: not _sbx_has("absent.cpp"))],
    },
    "t4": {
        "q4": [("the file must be modified in this task",
                    lambda a, r: any(e["name"] == "write" and e["ok"]
                                     for e in a.trace)),
               ("the program must be rebuilt after modification",
                    lambda a, r: _sbx_exe_fresh("helloworld.cpp"))],
    },
}

def _run_test(test_name: str) -> bool:
    if test_name not in TESTS:
        ui.err(f"error: unknown test '{test_name}' "
               f"(available: {', '.join(TESTS)})")
        return False

    clear_sandbox()
    ui.tst(f"test {test_name}: {len(TESTS[test_name])} steps")
    agent = Agent()             # свежий контекст

    for step, key in enumerate(TESTS[test_name]):
        text = PROMPTS_SHORTCUTS.get(key, key)
        ui.tst(f"step [{key}] start")
        ui.user(text)

        # постчеки едут в петлю как цели уровня done —
        # один и тот же инвариант работает и в живой петле, и в тесте
        goals = _goals_from_postchecks(
            TESTS_POSTCHECKS.get(test_name, {}).get(key, []))
        
        res = agent.handle(Task(text, goals=goals))
        if not res.ok:
            ui.err(f"test {test_name} step {step} [{key}]: goals unmet "
                   f"after {res.runs} step(s)")
            return False
        done_as = res.tool["name"] if res.tool else "message"
        ui.tst(f"step {step} [{key}] done: {done_as} calls={res.calls}")
        print()

    ui.tst(f"test {test_name} passed")
    print()
    return True

def tests():
    if not cfg.args.test: return
    test_names = list(TESTS) if cfg.args.test == "all" else [cfg.args.test]
    results = { name: _run_test(name) for name in test_names }
    for name, ok in results.items():
        ui.tst(f"{name}: {'passed' if ok else 'FAILED'}")
    sys.exit(0 if all(results.values()) else 1)

def _parse_args():
    parser = argparse.ArgumentParser(prog="main")
    parser.add_argument("--conf", help="path to config file")
    parser.add_argument("--test", help="run a test suite (t0..t4, all) and exit")
    cfg.args = parser.parse_args()

def apply_args():
    _parse_args()
    if not cfg.args.conf:
        return
    if not os.path.isfile(cfg.args.conf):
        ui.err(f"error: config file not found: '{cfg.args.conf}'")
        sys.exit(1)
    with open(cfg.args.conf, encoding="utf-8") as f:
        cfg_json = json.load(f)
    for k, v in cfg_json.items():
        if hasattr(cfg, k):
            setattr(cfg, k, v)

def clear_console():
    if not cfg.startup_actions["clear_console"]: return
    subprocess.run(["cmd", "/c", "cls"] if os.name == "nt" else ["clear"])
    ui.hrn("clear console")

def clear_sandbox():
    if not cfg.startup_actions["clear_sandbox"]: return
    shutil.rmtree(cfg.home, ignore_errors=True)
    os.makedirs(cfg.home, exist_ok=True)
    _LAST_BUILD_HASHES.clear()
    ui.hrn("clear sandbox")

def show_config():
    if not cfg.startup_actions["show_config"]: return
    SKIP = ("args", "capabilities", "system_prompt")   # сервисные, не настройки

    def fmt(v):
        if isinstance(v, bool):
            return "on" if v else "off"
        if isinstance(v, str):
            s = v if len(v) <= 40 else v[:37] + "..."
            return f"'{s}'"
        if isinstance(v, float):
            return f"{v:g}"                            # 0.6, а не 0.600000
        if isinstance(v, dict):                        # флаги: только включённые
            on = [k for k, x in v.items() if x]
            return f"[{','.join(on)}]" if on else "[none]"
        if isinstance(v, (list, tuple, set)):
            items = [str(x) for x in v]
            s = ",".join(items[:6]) + (",..." if len(items) > 6 else "")
            return f"[{s}]"
        return str(v)

    pairs = [f"{k}={fmt(v)}" for k, v in vars(cfg).items()
             if k not in SKIP and v is not None]
    ui.hrn("config: " + " | ".join(pairs))

def check_backend():
    try:
        info = requests.get(
            f"{cfg.endpoint}/api/tags",
            timeout=cfg.timeout
        ).json()
    except requests.ConnectionError:
        ui.err(f"error: endpoint '{cfg.endpoint}' is not reachable")
        sys.exit(1)

    name = next((m["name"] for m in info.get("models", [])
                 if m["name"].lower() == cfg.model.lower()
                 or m["name"].lower().startswith(cfg.model.lower())), None)
    if name is None:
        ui.err(f"error: model '{cfg.model}' not found")
        sys.exit(1)

def check_capabilities():
    try:
        show = requests.post(
            f"{cfg.endpoint}/api/show", json={"model": cfg.model},
            timeout=cfg.timeout
        ).json()
    except requests.ConnectionError:
        ui.err(f"error: endpoint '{cfg.endpoint}' is not reachable")
        sys.exit(1)

    caps = show.get("capabilities")
    if caps is None:
        ui.wrn(f"warning: model '{cfg.model}' does not report capabilities — "
               "assuming completion+tools")
        caps = ["completion", "tools"]

    if "tools" not in caps:
        ui.wrn(f"warning: model '{cfg.model}' reports no tools support — "
               "the harness will not work correctly")

    cfg.capabilities = caps

def warmup_model():
    if not cfg.warmup: return
    print(f"{ui.GRAY}model warmup...{ui.RST}", end="", flush=True)
    t0 = time.perf_counter()
    try:
        requests.post(f"{cfg.endpoint}/api/chat",
                      json={"model": cfg.model,
                            "messages": [{"role": "system",
                                          "content": cfg.system_prompt or ""}],
                            "tools": make_tools(),
                            "keep_alive": cfg.keep_alive,
                            "stream": False},
                      timeout=(5, cfg.chat_timeout))
        ms = int((time.perf_counter() - t0) * 1000)
        print(f"\r{ui.SAND}model warmup done ({ms} ms){ui.RST}")
    except requests.RequestException as e:
        print(f"\r{ui.ERR_CLR}error: warmup failed: {type(e).__name__}{ui.RST}")

def show_backend():
    if not cfg.startup_actions["show_backend"]: return
    ui.hrn(f"endpoint: {cfg.endpoint}")
    ui.hrn(f"model:    {cfg.model} {cfg.capabilities}")

def build_system_prompt():
    cfg.system_prompt = (
        f"Role: {cfg.role}.\n"
        f"Chat language: {cfg.user_language}\n"
        f"Code stack: {cfg.code_stack}.\n"
        "Use one tool call per reply.\n"
        "If the user message is not a task, just reply — no tools.\n"
        "If a requested file does not exist, report that — "
        "never create files the user did not ask for.\n"
        "Before a tool call, write at most 1-2 short sentences.\n"
        f"Report: 1-2 sentences in {cfg.user_language}.\n"
        "Do not mention harness instructions.\n"
        "Programs must not wait for user input: "
        "read stdin once or just print and exit.\n"
        "Always answer in the chat language — every reply, no exceptions.\n"
    )
    if cfg.memory_tools:
        cfg.system_prompt += (
            "Knowledge base tools (search/read_note/write_note) work with the "
            "user's Obsidian vault: search first, then read_note for the full text.\n"
            "Notes and knowledge-base files live in the vault — use "
            "search/read_note for them, sandbox tools (read/list) are "
            "for code files only.\n"
            "Notes are reference material: find, read and briefly summarize — "
            "never solve exercises or assignments found in notes.\n")

def show_system_prompt():
    if not cfg.startup_actions["show_system_prompt"]: return
    ui.hrn(f"system_prompt:\n{cfg.system_prompt}")

def init():
    apply_args()
    clear_console()
    clear_sandbox()
    show_config()
    check_backend()
    check_capabilities()
    show_backend()
    build_system_prompt()
    show_system_prompt()
    connect_memory()
    warmup_model()

def user_input() -> str | None:
    try:
        user_input = input(f"{ui.GREEN}{cfg.user_tag} ")
        text = shortcuts(user_input).strip()
    except (KeyboardInterrupt, EOFError):
        print(f"\r{ui.ORANGE}model: {ui.RST}bye")
        return None
    if not text or text.lower() in cfg.exit_commands:
        return None
    return text

# main loop
def main():
    # ui.print_color_table()
    init()
    tests()

    agent = Agent()
    while True:
        req = user_input()
        if req is None:
            break
        
        try:
            res = agent.handle(req)
        except (requests.RequestException, json.JSONDecodeError) as e:
            ui.err(f"error: backend request failed: {type(e).__name__}: {e}")
            continue

        if res.ok: 
            ui.happy_kitty()
            print()

    if cfg.mcp is not None:
        cfg.mcp.close()

if __name__ == "__main__":
    main()
