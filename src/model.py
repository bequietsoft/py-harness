"""Ф3: модель — модуль состояния запроса к бэкенду.

trim — обрезка истории по факту prompt_eval_count прошлого вызова;
stream_chat — один живой вызов со стримом (thinking/content на лету).
Состояние модуля: _LAST_PROMPT. 
Фасад ph.py реэкспортирует имена для тестов (ph.trim, ph.stream_chat).
"""
from __future__ import annotations
import json
import requests

from cfg import cfg
from ui import ui


_LAST_PROMPT = 0        # факт: prompt_eval_count последнего живого вызова ???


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


def build_payload(messages: list, tools: list | None) -> dict:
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


def normalize_calls(calls):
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


def stream_read(payload: dict) -> dict:
    """Один запрос со стримом: печатает thinking/content на лету,
    собирает content, calls, stats. Сериализация — одна: тело и в запрос,
    и в body_bytes."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ui.rst()                                    # сброс цвета перед стримом
    content, calls, stats, in_think = "", [], {}, False
    with requests.post(f"{cfg.endpoint}/api/chat", data=body,
                       headers={"Content-Type": "application/json"},
                       stream=True, timeout=(5, cfg.timeouts["chat"])) as r:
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
    return {"content": content, "calls": normalize_calls(calls), "stats": stats}


def stream_chat(history: list, tools: list | None = None) -> dict:
    global _LAST_PROMPT
    messages = trim(history, _LAST_PROMPT)
    payload = build_payload(messages, tools)
    out = stream_read(payload)
    if out["stats"].get("prompt_eval_count"):
        _LAST_PROMPT = out["stats"]["prompt_eval_count"]    # факт на следующий шаг
    return out
