import os
import re
import subprocess
import hashlib

from cfg import cfg
from ui import ui

from tools.base import register_tool, resolve_path, sandboxed

BUILD_RECIPES = {
    "debug":   ["g++", "-std=c++17", "-O0", "-g"],
    "release": ["g++", "-std=c++17", "-O2"],
}
RUN_RECIPES = {
    ".cpp": ["{exe}"],
    ".py":  ["python", "{src}"],
}
BUILD_EXT = frozenset(RUN_RECIPES) # единый источник для goals
LIST_HIDDEN_ARTIFACTS = {".exe", ".o", ".obj", ".out"}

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
                           "required": ["target"]}},
    "list":    {"hint": "list files",
                "params": {"type": "object", "properties": {}}},
    "delete":  {"hint": "delete a file",
                "params": {"type": "object",
                           "properties": {"target": {"type": "string"}},
                           "required": ["target"]}},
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

_LAST_BUILD_HASHES = {}    # src -> md5 последней сборки
_LAST_BUILD_TARGETS = {}   # src -> режим последней сборки ('debug'/'release')

def clear_build_cache():
    _LAST_BUILD_HASHES.clear()


# ────────────────────────────── helpers ───────────────────────────────


# run_execute _filter_compiler_output helper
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

# ────────────────────────────── runers ───────────────────────────────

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
                            timeout=cfg.timeouts["build"],
                            stdin=subprocess.DEVNULL)
        if cp.returncode != 0:
            return f"error: build failed ({mode})\n{_filter_compiler_output(cp.stderr)}"
        
        # запомним хэш последней сборки исходника
        h = hashlib.md5(open(src, "rb").read()).hexdigest()
        unchanged = _LAST_BUILD_HASHES.get(src) == h
        # if unchanged and _LAST_BUILD_TARGETS.get(src) == mode:
        #     # тот же исходник, тот же режим — повтор впустую: обрываем до запуска
        #     return ("error: source unchanged and target already built — "
        #             "call 'write' with new content, or report the result you have")
        rerun = unchanged and _LAST_BUILD_TARGETS.get(src) == mode
        _LAST_BUILD_HASHES[src] = h
        _LAST_BUILD_TARGETS[src] = mode


    # 4. запуск
    run_cmd = [p.format(src=src, exe=exe) for p in RUN_RECIPES[ext]]
    ui.cmd(f"cmd: {run_cmd}")
    try:
        cp = subprocess.run(run_cmd, capture_output=True, text=True,
                            encoding="utf-8", errors="replace",
                            timeout=cfg.timeouts["run"],
                            stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as e:
        out = e.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        return (f"error: program timed out after {cfg.timeouts["run"]}s — likely waits "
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

    # parts = [f"build ok ({mode})"]
    # if unchanged:
    parts = [f"already built ({mode}), rerun"] if rerun else [f"build ok ({mode})"]
    if unchanged and not rerun:
        parts.append(f"note: source unchanged — rebuilt as {mode}, "
            "output is from the rebuilt binary")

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

# ────────────────────────────── registration ──────────────────────────

for _name, _fn in {
    "write": run_write, "read": run_read, "list": run_list,
    "delete": run_delete, "execute": run_execute
}.items():
    register_tool(
        _name, 
        TOOL_SPECS[_name]["hint"], 
        TOOL_SPECS[_name]["params"], _fn
    )