import os
import sys          # был нужен и раньше: POSIX-ветка _drain_stdin, _ANSI
import time         # happy_kitty: time.monotonic, time.sleep

from cfg import cfg

_ANSI = True # sys.stdout.isatty() # гасить ANSI, когда stdout не терминал

class UI:
    RST        = "\033[0m"        if _ANSI else ""
    GRAY       = "\033[90m"       if _ANSI else ""
    GREEN      = "\033[38;5;114m" if _ANSI else ""
    SAND       = "\033[38;5;180m" if _ANSI else ""
    ORANGE     = "\033[38;5;214m" if _ANSI else ""
    YELLOW     = "\033[38;5;226m" if _ANSI else ""
    ERR_CLR    = "\033[38;5;160m" if _ANSI else ""
    BLUE       = "\033[38;5;33m"  if _ANSI else ""
    BASH_CLR   = "\033[38;5;229m" if _ANSI else ""
    MEMORY_CLR = "\033[38;5;139m" if _ANSI else ""

    def _say(self, text: str, color: str = "") -> None:
        print(f"{color}{text}{self.RST}" if color else text)

    def raw(self, text: str) -> None: self._say(text, self.GRAY)
    def err(self, text: str) -> None: self._say(text, self.ERR_CLR)
    def hrn(self, text: str) -> None: self._say(text, self.SAND)
    def cmd(self, text: str) -> None: self._say(text, self.BASH_CLR)
    def wrn(self, text: str) -> None: self._say(text, self.YELLOW)
    def tst(self, text: str) -> None: self._say(text, self.BLUE)
    def mod(self, text: str) -> None: self._say(text, self.ORANGE)
    def mem(self, text: str) -> None: self._say(text, self.MEMORY_CLR)

    def user(self, text: str) -> None:
        print(f"{self.GREEN}{cfg.user_tag} {text}{self.RST}")

    def _fmt_t(self, t: float) -> str:
        return f"{t:.2f}s" if t >= 1 else f"{t*1000:.0f}ms"
    
    def stat(self, stats: dict, context_len: int = 0,
             gen_time: float = 0.0, tool_time: float = 0.0) -> None:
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
        if gen_time:
            parts.append(f"gt {self._fmt_t(gen_time)}")
        if tool_time:
            parts.append(f"tt {self._fmt_t(tool_time)}")
        self.raw(" | ".join(parts))

    def rst(self) -> None: print(f"{ui.RST}", end="", flush=True)

    def tool_report(self, name: str, text: str) -> None:
        """Отчёт тула: заголовок песочный, тело — белое,
        stdout — голубой как cmd, stderr — красный."""
        self._say(f"called tool: '{name}'", self.SAND)
        body_is_error = text.startswith(f"{cfg.error_tag}:")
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

ui = UI() # single entity