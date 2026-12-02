__version__ = "0.1.0"

import subprocess
import tempfile
import os
import sys
import argparse
import requests
import json
import time
import re

from types import SimpleNamespace

C_SYS = "\033[38;5;180m" # песочный
C_RAW = "\033[90m"       # т.серый
C_MDL = "\033[38;5;214m" # оранжевый
C_USR = "\033[38;5;114m" # салатовый
C_HNS = "\033[38;5;180m" # песочный
C_ERR = "\033[38;5;196m" # красный
C_RST = "\033[0m"        # по умолчанию
C_WRN = "\033[38;5;226m" # жёлтый

cnf = SimpleNamespace(
    debug         = True,
    startup       = { "clear_console": False },

    endpoint      = "http://localhost:11434",
    model         = "lfm3:1.7b",
    home          = "sandbox",
    max_ctx_pairs = 20,
    max_auto_runs = 5,
    
    tools = {
        "message": {
            "content": False, "target": False, "implemented": True,
            "hint": "plain talk, 'content' empty"
        },

        "write": {
            "content": True, "target": True, "implemented": True,
            "hint": "create a file: full code in 'content', file path in 'target'"
        },

        "read": {
            "content": False, "target": True, "implemented": True,
            "hint": "read a file: file path in 'target'"
        },

        "edit": {
            "content": True, "target": True, "implemented": False
        },

        "execute": {
            "content": False, "target": True, "implemented": True,
            "hint": "command to build and run roject. target: 'debug' or 'release', "
                    "default target is 'debug' (do NOT write commands in 'content')"
        }
    },

    default_tool = "message",

    role = (
        "You are a fast and accurate coding assistant. "
        "Reply with exactly one tool call as JSON. "
    ),

    context = [],
    
    temperature = 0.2,
    num_ctx = 4096
)

def load_config(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
    except FileNotFoundError:
        print(f"config error: file not found: {path}")
        sys.exit(1)
    except json.JSONDecodeError as e:
        print(f"config error: {e}")
        sys.exit(1)

    for key, value in user.items():
        if not hasattr(cnf, key):
            print(f"warning: unknown config key {key!r} ignored")
            continue
        setattr(cnf, key, value)

    if cnf.default_tool not in cnf.tools:
        print(f"warning: default_tool '{cnf.default_tool}' not in tools, "
              f"falling back to '{next(iter(cnf.tools))}'")
        cnf.default_tool = next(iter(cnf.tools))

    for name, spec in cnf.tools.items():
        spec.setdefault("stub", "run_" + name)

def parse_args():
    p = argparse.ArgumentParser(prog="py-pblc")
    p.add_argument("--conf", help = "path to config file ")
    # p.add_argument("--model", default=MODEL, help="ollama model name [UNDER CONSTRUCTION]")
    # p.add_argument("--goal", help="session goal for the tutor [UNDER CONSTRUCTION]")
    return p.parse_args()

def ensure_model():
    try:
        res = requests.get(f"{cnf.endpoint}/api/tags", timeout=2)
        res.raise_for_status()
        installed_models = [m["name"] for m in res.json()["models"]]
        
        print("installed models:")
        for m in installed_models:
            print(f"  - {m}")

        if cnf.model not in installed_models:
            print(f"model {cnf.model} not found, downloading...")
            with requests.post(f"{cnf.endpoint}/api/pull", json={"name": cnf.model}, stream=True) as pull:
                for line in pull.iter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    if "error" in data:
                        raise RuntimeError(data["error"])
                    if data.get("done"):
                        break
    except requests.ConnectionError:
        print(f"ERROR: ollama is not reachable at {cnf.endpoint}")
        return False
    return True

def check_model_capabilities():
    caps = requests.post(f"{cnf.endpoint}/api/show", json={"name": cnf.model}).json()
    print(f"{C_SYS}endpoint: {cnf.endpoint}")
    print(f"{C_SYS}model:    {cnf.model}")
    print(f"{C_SYS}caps:     {caps.get('capabilities')}{C_RST}\n")
    return "tools" in caps.get("capabilities", [])

def build_system_prompt() -> str:
    tools_parts = []
    for name, spec in cnf.tools.items():
        hint = spec.get("hint", "")
        if not spec.get("implemented"):
            hint = f"not implemented — use '{cnf.default_tool}'"
        tools_parts.append(f"{name} ({hint})" if hint else name)

    return (
        cnf.role
        + f"Default tool is '{cnf.default_tool}'. Use it for any conversation. "
        + "Example: {\"tool\": \"message\", \"target\": \"\", "
        + "\"content\": \"\", \"answer\": \"Hi! What should I build?\"} "
    
        + "Use 'write' ONLY when the user explicitly asks to create or save code. "
        + "Example write: {\"tool\": \"write\", \"target\": \"helloworld.cpp\", "
        + "\"content\": \"...\", \"answer\": \"Saved helloworld.cpp.\"} "

        + f"Tools: {', '.join(tools_parts)}. "
    )

def build_system_schema():
    return {
        "type": "object",
        "properties": {
            "tool":    {"type": "string", "enum": list(cnf.tools)},
            "target":  {"type": "string", 
                        "description": "Relative file path, e.g. 'helloworld.cpp'. "
                                       "Empty string for 'message'."},
            "content": {"type": "string", "description": "Code or text"},
            "answer":  {"type": "string",
                        "description": "Simple brief one short sentence. "
                                       "Never include code here."},
        },
        "required": ["tool", "answer", "target", "content"],
    }

def trim_context(context):
    if len(context) <= cnf.max_ctx_pairs:
        return context
    return [context[0]] + context[-(cnf.max_ctx_pairs - 1):]

def make_payload(context):
    # IDEA: build_system_schema адаптивно под последний prompt из context ?
    return {
        "model":  cnf.model,
        "keep_alive": -1,
        "stream": True,
        "think":  False,
        "format": build_system_schema(), # TODO: MVP version, need copy optimize
        "messages": trim_context(context), # TODO: MVP version, need copy optimize
        "options": {
            "temperature": cnf.temperature, 
            "num_ctx": cnf.num_ctx
        },
    }

class Stats:
    """Накопитель телеметрии одного запроса."""

    def __init__(self):
        self.t_start = None
        self.t_last = 0.0
        self.n_tokens = 0
        self.live_rate = None
        self.meta = {}
        self.total = 0.0

    def tick(self):
        """Учесть один поступивший токен."""
        self.n_tokens += 1
        now = time.perf_counter()
        if self.t_start is None:
            self.t_start = now
            self.t_last = now
        elif now - self.t_last >= 1.0:
            self.live_rate = self.n_tokens / (now - self.t_start)
            self.t_last = now

    def finish(self):
        """Завершить замер — вызвать после конца стрима."""
        if self.t_start is not None:
            self.total = time.perf_counter() - self.t_start

    def print(self, context_size):
        gen_s = self.meta.get("eval_duration", 0) / 1e9
        gen_n = self.meta.get("eval_count", 0)
        pr_s = self.meta.get("prompt_eval_duration", 0) / 1e9
        pr_n = self.meta.get("prompt_eval_count", 0)

        parts = []
        if gen_n and gen_s:
            parts.append(f"gen: {gen_n / gen_s:.1f} tok/s")
        if self.live_rate is not None:
            parts.append(f"live: {self.live_rate:.1f} tok/s")
        if pr_n and pr_s:
            parts.append(f"prompt: {pr_n / pr_s:.1f} tok/s")

        parts.append(f"context: {context_size} ")
        parts.append(f"wall time: {self.total:.2f}s")
        if parts:
            print(f"{C_RAW}{' | '.join(parts)}{C_RST}")

def stream_chat(history):
    """
    Отправить запрос и напечатать ответ по мере генерации.
    Возвращает (полный_ответ, stats).
    """

    stats = Stats()
    res = ""
    with requests.post(
        f"{cnf.endpoint}/api/chat", 
        json = make_payload(history),
        stream = True, timeout = 120) as r:

        for line in r.iter_lines():
            if not line:
                continue
            chunk = json.loads(line)
            piece = chunk["message"]["content"]
            print(piece, end="", flush=True)
            res += piece

            stats.tick()
            if chunk.get("done"):
                stats.meta = chunk

    stats.finish()
    print()###
    return res, stats

def response_parsing(raw: str) -> dict:
    res = json.loads(raw)

    if not isinstance(res, dict):
        raise ValueError("res is not an object")

    tool = res.get("tool")
    if tool not in cnf.tools:
        raise ValueError(f"unknown tool: {tool!r}")

    if not isinstance(res.get("answer"), str):
        raise ValueError("field 'answer' must be a string")

    res["target"] = res.get("target") or ""
    res["content"] = res.get("content") or ""

    spec = cnf.tools[tool]

    # модель иногда шлёт двойные экранированные переводы строк
    # TODO: доделать, есть риски 
    # Замена сработает и на настоящем \n внутри строковых литералов C++
    if "\\n" in res["content"]:
        res["content"] = res["content"].replace("\\n", "\n")

    # инварианты из cnf
    if not spec.get("content"):
        res["content"] = ""

    if spec.get("target") and not res["target"]:
        raise ValueError(f"tool '{tool}' requires 'target'")

    if spec.get("content") and not res["content"]:
        raise ValueError(f"tool '{tool}' requires non-empty 'content'")

    if not spec.get("implemented"):
        res["content"] = ""   # заглушка ничего не запускает

    return res

def strip_fences(text: str) -> str:
    return re.sub(
        r"^\s*```[a-z]*\n?|```\s*$", "", text, flags=re.MULTILINE
    ).strip()

def resolve_path(target: str) -> str:
    """Только относительные пути внутри cnf.home — без выхода наружу."""
    target = (target or "").replace("\\", "/").lstrip("/")
    parts = [p for p in target.split("/") if p not in ("", ".", "..")]
    if not parts:
        raise ValueError("target must be a file path")
    return os.path.join(cnf.home or os.getcwd(), *parts)


def run_message(target: str, content: str) -> str:
    return ""   # plain talk — harness ничего не делает


def run_write(target: str, content: str) -> str:
    path = resolve_path(target)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(strip_fences(content))
    cnf.entry = path

    # return f"saved: {path}"
    res = f"saved: {path}\n"
    ext = os.path.splitext(path)[1].lower()
    if ext in BUILD_RECIPES:
        res += "Call 'execute' to build and run the project."
    return res


def run_read(target: str, content: str) -> str:
    """Прочитать файл из cnf.home. target — путь."""
    path = resolve_path(target)
    if not os.path.isfile(path):
        return f"error: file not found: {path}"
    with open(path, encoding="utf-8") as f:
        return f"file: {path}\n{f.read()}"


def run_edit(target: str, content: str) -> str:
    return f"error: tool 'edit' is not implemented yet"


# compiled
BUILD_RECIPES = {
    ".cpp": {"cmd": ["g++", "-std=c++17", "{flags}", "{src}", "-o", "{out}"]},
    ".c":   {"cmd": ["gcc", "-std=c11", "{flags}", "{src}", "-o", "{out}"]},
    ".go":  {"cmd": ["go", "build", "-o", "{out}", "{src}"]},
}

# interpreted
RUN_RECIPES = {
    ".py":  {"cmd": ["python", "{src}"]},
    ".js":  {"cmd": ["node", "{src}"]},
    ".php": {"cmd": ["php", "{src}"]},
    ".sh":  {"cmd": ["bash", "{src}"]},
}


def _exec(cmd: list, timeout: int) -> str:
    """Выполнить команду, вернуть стандартный отчёт. Единая точка subprocess."""
    if cnf.debug:
        print(f"{C_HNS}cmd: {cmd}{C_RST}")

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return "error: tool not found on PATH: " + cmd[0]
    except subprocess.TimeoutExpired:
        return f"error: exceeded {timeout}s limit"

    report = f"exit code: {r.returncode}"
    if r.stdout:
        report += f"\nstdout:\n{r.stdout}"
    if r.stderr:
        report += f"\nstderr:\n{r.stderr}"
    return report


def run_execute(target: str, content: str) -> str:
    """Единая операция: собрать (если нужно) и запустить проект cnf.entry."""
    if not getattr(cnf, "entry", None):
        return "error: no project entry — write a file first"
    if not os.path.isfile(cnf.entry):
        return f"error: entry file not found: {cnf.entry}"

    ext = os.path.splitext(cnf.entry)[1].lower()
    base = os.path.splitext(cnf.entry)[0]
    exe = base + (".exe" if os.name == "nt" else "")
    # для .go out — имя бинарника без пути внутри модуля: оставить как есть,
    # сработает, пока entry лежит в корне cnf.home

    build = BUILD_RECIPES.get(ext)
    if build:  # --- компилируемый язык: build -> run ---
        mode = (target or "").strip().lower() or "debug"
        if mode not in ("debug", "release"):
            return f"error: unknown build mode '{target}' (debug/release)"
        
        flags = ["-O0", "-g"] if mode == "debug" else ["-O2"]

        cmd = []
        for p in build["cmd"]:
            if p == "{flags}":
                cmd.extend(flags) # раскрываем в отдельные токены
            else:
                cmd.append(p.format(src=cnf.entry, out=exe))
        
        out = _exec(cmd, 30)
        if out.startswith("error") or "exit code: 0" not in out:
            return f"build ({mode}) failed:\n{out}"

        report = f"build ok ({mode})\n"
        run_out = _exec([exe], 10)
    else:       # --- интерпретируемый язык: только run ---
        runner = RUN_RECIPES.get(ext)
        if not runner:
            return f"error: no recipe for {ext or 'unknown file type'}"

        report = ""
        cmd = [p.format(src=cnf.entry) for p in runner["cmd"]]
        run_out = _exec(cmd, 15)

    return report + run_out




def init(): 
    args = parse_args()
    if args.conf:
        load_config(args.conf)

    if cnf.startup["clear_console"]:
        subprocess.run(["cmd", "/c", "cls" if os.name == "nt" else "clear"])

    if not ensure_model() or not check_model_capabilities():
            sys.exit(1)




def shortcuts(i): 
    r = i
    if i == 'q0': r = "hi"
    if i == 'q1': r = "make helloworld.cpp and run"
    if i == 'q2': r = "add some functionality in"
    if i == 'q3': r = "great! nice work!"
    if i == 'q4': r = "now i want see it in OOP style"
    if i == 'q5': r = "run project"
    if i == 'q6': r = "создай файл helloworld.cpp, скомпилируй и запусти"
    if i == 'q7': r = "code something"
    if i == 'q8': r = "create python script"
    if i == 'q9': r = "test tools"

    print(f"   ->", r)
    return r


def main():

    tool_runers_map = {
        "message": run_message,
        "write":   run_write,
        "read":    run_read,
        "edit":    run_edit,
        "execute": run_execute,
    }

    init()
    
    cnf.context = [{ "role": "system", "content": build_system_prompt() }]

    try:
        while True:
            try:
                user_input = shortcuts(input(f"{C_USR}user: {C_RST}").strip())
            except (KeyboardInterrupt, EOFError):
                print(f"\r{C_MDL}model: {C_RST}bye")
                break
            if not user_input or user_input.lower() in ("exit", "quit", "bye", "q"):
                break

            cnf.context.append({"role": "user", "content": user_input})

            auto_runs = 0
            prev_action = None

            while True:
                print(f"{C_RAW}raw: ", end="")
                try:
                    res_raw, stats = stream_chat(cnf.context)
                    res = response_parsing(res_raw)
                except (ValueError, KeyError) as e:
                    print(f"\n{C_ERR}invalid res: {e}{C_RST}")
                    if auto_runs < cnf.max_auto_runs:
                        auto_runs += 1
                        cnf.context.append({
                            "role": "user",
                            "content": 
                                f"invalid res: {e}. "
                                +"Return the JSON again, corrected.",
                        })
                        continue
                    break

                stats.print(len(cnf.context))

                content = res["content"]

                print(f"{C_MDL}model: {C_RST}{res['answer']}")
                if content:
                    print(f"{C_RAW}content:\n{content}{C_RST}")

                tool_runner = tool_runers_map.get(res["tool"])
                
                if tool_runner is None:
                    run_report = f"{C_ERR}error: no runner for tool '{res['tool']}'{C_RST}"
                else:
                    run_report = tool_runner(res["target"], content)

                if run_report:
                    print(f"{C_HNS}harness:\n{run_report}{C_RST}\n")

                # повтор той же операции — не лезет в контекст снова
                action = (res["tool"], res["target"], content)
                # if action == prev_action or not run_report:
                if not run_report:
                    cnf.context.append({"role": "assistant", "content": res_raw})
                    break

                auto_runs += 1
                # prev_action = action
                if auto_runs > cnf.max_auto_runs:
                    print(f"{C_ERR}error: tool loop exceeded "
                          f"{cnf.max_auto_runs} steps "
                          f"(last action: {action[0]} '{action[1]}')\n"
                          f"{C_RST}")
                    break

                is_error = run_report.startswith("error")
                is_repeat = action == prev_action
                cnf.context.append({"role": "assistant", "content": res_raw})
                cnf.context.append({
                    "role": "user",
                    # "content": f"tool result:\n{run_report}\n"
                    #            + ("Fix the problem and try again."
                    #               if is_error else
                    #               "The harness already performed the action. "
                    #               "Do not repeat the same tool call. "
                    #               "Explain the result briefly (max 256 chars)."),
                    "content": f"tool result:\n{run_report}\n"
                               + ("Fix the problem and try again."
                                  if is_error else
                                  "You already performed this exact action. "
                                  "Do not repeat it. Proceed to the next step "
                                  "or reply with 'message'."
                                  if is_repeat else
                                  "The harness already performed the action. "
                                  "Do not repeat the same tool call. "
                                  "Explain the result briefly (max 256 chars)."),
                })
                prev_action = action

            # nex iteration
            print()

    except KeyboardInterrupt:
        print(f"\n{C_MDL}model: {C_RST}interrupted, bye")


if __name__ == "__main__":
    main()
