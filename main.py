import requests
import json
import time

DIM    = "\033[90m"        # тёмно-серый
ORANGE = "\033[38;5;208m"  # оранжевый из 256-палитры
RESET  = "\033[0m"

MODEL_NAME    = "lfm3:1.7b"
# MODEL_NAME    = "Mistral"
BASE_URL_PORT = "http://localhost:11434"
MAX_HISTORY   = 20

SCHEMA = {
    "type": "object",
    "properties": {
        "answer":    {"type": "string",  "description": "Explanation for the student"},
        "code":      {"type": "string",  "description": "C++ code snippet, empty string if none"},
        "needs_run": {"type": "boolean", "description": "True if the code should be compiled and executed"},
    },
    "required": ["answer", "needs_run"],
}

def ensure_model(name: str):
    r = requests.get(f"{BASE_URL_PORT}/api/tags", timeout=5)
    r.raise_for_status()
    installed = [m["name"] for m in r.json()["models"]]
    if name not in installed:
        print(f"model {name} not found, downloading...")
        with requests.post(f"{BASE_URL_PORT}/api/pull", json={"name": name}, stream=True) as pull:
            for line in pull.iter_lines():
                if not line:
                    continue
                data = json.loads(line)
                if "error" in data:
                    raise RuntimeError(data["error"])
                if data.get("done"):
                    break

def check_capabilities():
    caps = requests.post(f"{BASE_URL_PORT}/api/show", json={"name": MODEL_NAME}).json()
    print(f"{ORANGE}{BASE_URL_PORT}/{MODEL_NAME} {DIM}{caps.get('capabilities')}{RESET}\n")
    return "tools" in caps.get("capabilities", [])

def trim_history(history):
    if len(history) <= MAX_HISTORY:
        return history
    return [history[0]] + history[-(MAX_HISTORY - 1):]

def make_payload(history):
    return {
        "model": MODEL_NAME,
        "messages": trim_history(history),
        "stream": True,
        "format": SCHEMA, # structured output
        "options": {
            "temperature": 0.2, 
            "num_ctx": 4096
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
        self.total = time.perf_counter() - self.t_start

    def print(self, context_size):
        gen_s = self.meta.get("eval_duration", 0) / 1e9
        gen_n = self.meta.get("eval_count", 0)
        pr_s = self.meta.get("prompt_eval_duration", 0) / 1e9
        pr_n = self.meta.get("prompt_eval_count", 0)

        parts = []
        if gen_n and gen_s:
            parts.append(f"gen: {gen_n} tok за {gen_s:.2f}s = {gen_n / gen_s:.1f} tok/s")
        if self.live_rate is not None:
            parts.append(f"live: {self.live_rate:.1f} tok/s")
        if pr_n and pr_s:
            parts.append(f"prompt: {pr_n} tok за {pr_s:.2f}s = {pr_n / pr_s:.1f} tok/s")
        if parts:
            print(f"{DIM}{' | '.join(parts)}{RESET}")

        print(f"{DIM}context size: {context_size}, wall time: {self.total:.2f}s{RESET}")

def stream_chat(history):
    """
    Отправить запрос и напечатать ответ по мере генерации.
    Возвращает (полный_ответ, stats).
    """

    stats = Stats()
    reply = ""
    with requests.post(f"{BASE_URL_PORT}/api/chat", json=make_payload(history),
                       stream=True, timeout=120) as r:
        for line in r.iter_lines():
            if not line:
                continue
            chunk = json.loads(line)
            piece = chunk["message"]["content"]
            print(piece, end="", flush=True)
            reply += piece

            stats.tick()
            if chunk.get("done"):
                stats.meta = chunk

    stats.finish()
    print()
    return reply, stats

def parse_reply(raw: str) -> dict:
    """Проверить структуру ответа модели. Возвращает словарь или raises."""
    reply = json.loads(raw) # невалидный JSON -> ValueError наружу
    if not isinstance(reply, dict):
        raise ValueError("reply is not an object")
    if not isinstance(reply.get("answer"), str):
        raise ValueError("field 'answer' must be a string")
    if not isinstance(reply.get("needs_run"), bool):
        raise ValueError("field 'needs_run' must be boolean")
    reply.setdefault("code", "")
    return reply


def main():
    has_tools = check_capabilities()

    history = [{"role": "system", "content": "You are C++ repetitor. Always answer in the given JSON schema."}]
    try:
        while True:
            try:
                user_input = input(f"{ORANGE}user:{RESET} ").strip()
            except (KeyboardInterrupt, EOFError):
                # Ctrl+C или Ctrl+D в момент ввода — прощаемся
                print(f"\r{ORANGE}model: {RESET}bye")
                break
    
            if not user_input \
                or user_input == "exit" \
                or user_input == "quit" \
                or user_input == "bye":
                break

            history.append({"role": "user", "content": user_input})

            print(f"{DIM}model(raw): ", end="")
            try:
                raw, stats = stream_chat(history)
                parsed = parse_reply(raw)
            except (ValueError, KeyError) as e:
                print(f"\n{DIM}invalid reply: {e}{RESET}\n")
                history.pop() # не портим историю битым ответом
                continue

            print()
            stats.print(len(history))

            print(f"{ORANGE}model:{RESET} {parsed['answer']}")
            if parsed["code"]:
                print(f"{DIM}code:\n{parsed['code']}{RESET}")
            if parsed["needs_run"]:
                print(f"{DIM}[here run_cpp_code() would execute the snippet]{RESET}")

            # в историю кладём ответ как есть — модель видит свой формат
            history.append({"role": "assistant", "content": raw})
            print()

    except KeyboardInterrupt:
        # Ctrl+C во время генерации ответа
        print(f"\n{ORANGE}model: {RESET}interrupted, bye")


if __name__ == "__main__":
    main()
