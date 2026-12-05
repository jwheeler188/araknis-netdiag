"""Small terminal helpers: colours, menus, questions, paging."""
import getpass
import os
import re
import shutil
import subprocess
import sys
import webbrowser

_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
if os.name == "nt":
    os.system("")  # turns on ANSI colours in Windows 10+ consoles


def _c(code, s):
    return f"\x1b[{code}m{s}\x1b[0m" if _COLOR else s


class UI:
    red = staticmethod(lambda s: _c("31;1", s))
    green = staticmethod(lambda s: _c("32", s))
    yellow = staticmethod(lambda s: _c("33", s))
    blue = staticmethod(lambda s: _c("36", s))
    bold = staticmethod(lambda s: _c("1", s))
    dim = staticmethod(lambda s: _c("2", s))

    def width(self):
        return max(60, min(shutil.get_terminal_size((100, 30)).columns, 140))

    def clear(self):
        if sys.stdout.isatty():
            os.system("cls" if os.name == "nt" else "clear")

    def say(self, s=""):
        print(s, flush=True)

    def info(self, s):
        print(self.blue(s), flush=True)

    def ok(self, s):
        print(self.green(s), flush=True)

    def warn(self, s):
        print(self.yellow(s), flush=True)

    def error(self, s):
        print(self.red(s), flush=True)

    def note(self, s):
        print(self.dim(s), flush=True)

    def header(self, title, sub=None):
        w = self.width()
        print(self.bold("=" * w))
        print(self.bold(" " + title))
        if sub:
            for line in sub if isinstance(sub, list) else [sub]:
                print(" " + line)
        print(self.bold("=" * w), flush=True)

    def banner_warning(self, lines):
        w = self.width()
        print(self.red("!" * w))
        for l in lines:
            print(self.red("!! ") + self.bold(l))
        print(self.red("!" * w), flush=True)

    # ----------------------------------------------------------- questions
    def ask(self, prompt, default=None, allow_blank=False):
        while True:
            d = f" [{default}]" if default not in (None, "") else ""
            try:
                a = input(f"{prompt}{d}: ").strip()
            except EOFError:
                # Input piped in from a file or another program has run out.
                if default is None and not allow_blank:
                    print()
                    raise SystemExit("Input ended before this question was answered: " + prompt)
                a = ""
            if not a and default is not None:
                return str(default)
            if a or allow_blank:
                return a

    def ask_int(self, prompt, default=None, lo=None, hi=None):
        tries = 0
        while True:
            a = self.ask(prompt, default)
            if a.isdigit() and (lo is None or int(a) >= lo) and (hi is None or int(a) <= hi):
                return int(a)
            tries += 1
            if tries > 20 and not sys.stdin.isatty():
                raise SystemExit("Too many invalid answers in piped input: " + prompt)
            rng = f" between {lo} and {hi}" if lo is not None and hi is not None else ""
            self.warn(f"Please type a number{rng}.")

    def ask_password(self, prompt):
        try:
            return getpass.getpass(f"{prompt} (typing is hidden): ")
        except (EOFError, KeyboardInterrupt):
            return ""

    def yes(self, prompt, default=True):
        d = "Y/n" if default else "y/N"
        while True:
            try:
                a = input(f"{prompt} [{d}]: ").strip().lower()
            except EOFError:
                a = ""
            if not a:
                return default
            if a in ("y", "yes"):
                return True
            if a in ("n", "no"):
                return False

    def confirm_word(self, word, prompt):
        try:
            a = input(self.bold(f"{prompt}: ")).strip()
        except EOFError:
            a = ""
        return a == word

    def menu(self, title, options, sub=None, clear=True):
        """options: list of (key, label). Returns the chosen key (lower case)."""
        if clear:
            self.clear()
        self.header(title, sub)
        for k, label in options:
            if k == "-":
                print()
                continue
            print(f"  {self.bold(k.upper()):>4}  {label}")
        print()
        keys = {k.lower() for k, _ in options if k != "-"}
        while True:
            try:
                a = input("Choose an option: ").strip().lower()
            except EOFError:
                return "q" if "q" in keys else "b"
            if a in keys:
                return a
            self.warn("That isn't one of the options - type the number or letter shown.")

    def pause(self, msg="Press Enter to continue"):
        try:
            input(self.dim(msg + " ..."))
        except EOFError:
            pass

    def page(self, text, title=None):
        """Show long text a screenful at a time."""
        lines = text.split("\n")
        h = max(10, shutil.get_terminal_size((100, 30)).lines - 3)
        if title:
            self.header(title)
        if not sys.stdout.isatty() or len(lines) <= h:
            print(text)
            self.pause()
            return
        i = 0
        while i < len(lines):
            print("\n".join(lines[i:i + h]))
            i += h
            if i >= len(lines):
                break
            try:
                a = input(self.dim(f"-- {min(i, len(lines))}/{len(lines)} lines: Enter = more, Q = stop -- ")).strip().lower()
            except EOFError:
                break
            if a == "q":
                return
        self.pause()

    # ------------------------------------------------------------ helpers
    def open_path(self, path):
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", path])
            elif os.name == "nt":
                os.startfile(path)  # noqa
            else:
                subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            return False

    def open_browser(self, path):
        try:
            return webbrowser.open("file://" + os.path.abspath(path))
        except Exception:
            return False


def table(rows, cols, widths=None):
    """rows: list of dicts; cols: list of (key, heading). Returns text."""
    widths = widths or {}
    w = {}
    for k, h in cols:
        w[k] = widths.get(k) or min(max([len(h)] + [len(str(r.get(k, ""))) for r in rows]), 48)
    out = ["  ".join(h.ljust(w[k]) for k, h in cols), "  ".join("-" * w[k] for k, _ in cols)]
    for r in rows:
        out.append("  ".join(str(r.get(k, ""))[:w[k]].ljust(w[k]) for k, _ in cols))
    return "\n".join(out)


def strip_ansi(s):
    return re.sub(r"\x1b\[[0-9;]*m", "", s)
