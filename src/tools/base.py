import os
from typing import Callable

from cfg import cfg


# ────────────────────────────── tool registry ──────────────────────

RUNNERS: dict = {}          # name -> callable(**args) -> report(str)
TOOL_SPECS: dict = {}       # name -> {"hint": str, "params": dict}
VAULT_TOOLS: set = set()    # тула, чей отчёт сохраняется в trace.result


def register_tool(name: str, hint: str, params: dict,
                  fn: Callable, vault: bool = False) -> None:
    """Регистрирует готовый раннер и его спеку. Вызывается модулями-плагинами
    (files, mcp_client) после определения функций."""
    RUNNERS[name] = fn
    TOOL_SPECS[name] = {"hint": hint, "params": params}
    if vault:
        VAULT_TOOLS.add(name)


def make_tools() -> list[dict]:
    return [{"type": "function",
             "function": {"name": n, "description": s["hint"],
                          "parameters": s["params"]}}
            for n, s in TOOL_SPECS.items()]


def sandboxed(fn: Callable) -> Callable:
    """Перехватывает ошибки раннеров и возвращает их в отчёт-формате модели.
    TypeError/AttributeError — баги кода: пробрасываем, не маскируем."""
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ValueError as e:             # resolve_path: выход из песочницы
            return f"{cfg.error_tag}: {e}"
        except (TypeError, AttributeError):
            raise                           # баг кода — не прятать
        except Exception as e:              # open, os.remove, subprocess — страховка
            return f"{cfg.error_tag} runner failure: {type(e).__name__}: {e}"
    return wrapper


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
