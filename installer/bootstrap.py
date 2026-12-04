#!/usr/bin/env python3
"""Installer / launcher for the Araknis Network Diagnostic.

Run by the 'START HERE' file for your computer. It:
  1. checks this computer has what the tool needs (Python 3.8+, venv, pip)
  2. asks where the working folder should be (first run only)
  3. copies the program into <working folder>/program
  4. creates a private Python environment there and installs paramiko (for SSH)
  5. starts the menu

Uses only the Python standard library. Nothing outside the working folder is
changed, except one small settings file in your home folder
(.araknis_netdiag.json) that remembers where the working folder is.
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
SRC = os.path.join(PKG, "app")
HOME_CFG = os.path.join(os.path.expanduser("~"), ".araknis_netdiag.json")
WIN = os.name == "nt"

GREEN, RED, YEL, BOLD, END = ("\x1b[32m", "\x1b[31;1m", "\x1b[33m", "\x1b[1m", "\x1b[0m")
if WIN:
    os.system("")
if not sys.stdout.isatty():
    GREEN = RED = YEL = BOLD = END = ""


def ok(s):
    print(f"  {GREEN}[OK]{END}   {s}", flush=True)


def bad(s):
    print(f"  {RED}[FAIL]{END} {s}", flush=True)


def warn(s):
    print(f"  {YEL}[!]{END}    {s}", flush=True)


def version_of_source():
    with open(os.path.join(SRC, "netdiag", "__init__.py")) as f:
        for line in f:
            if line.startswith("__version__"):
                return line.split("=")[1].strip().strip('"\'')
    return "0"


def load_home():
    try:
        with open(HOME_CFG) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_home(d):
    cur = load_home()
    cur.update(d)
    with open(HOME_CFG, "w") as f:
        json.dump(cur, f, indent=2)


def venv_python(prog):
    return os.path.join(prog, ".venv", "Scripts" if WIN else "bin", "python.exe" if WIN else "python")


def run(cmd, quiet=False):
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE if quiet else None,
                           stderr=subprocess.STDOUT if quiet else None, text=True)
        return r.returncode, (r.stdout or "") if quiet else ""
    except OSError as e:
        return 1, str(e)


def check_python():
    print(f"\n{BOLD}Checking this computer{END}")
    v = sys.version_info
    if v < (3, 8):
        bad(f"Python {v.major}.{v.minor} is too old (3.8 or newer is needed).")
        print("        Install the current Python from https://www.python.org/downloads/ and run this again.")
        return False
    ok(f"Python {v.major}.{v.minor}.{v.micro}  ({sys.executable})")
    try:
        import venv  # noqa: F401
        import ensurepip  # noqa: F401
        ok("Python's 'venv' and 'pip' modules are available")
    except ImportError:
        bad("Python's 'venv' module is missing.")
        if sys.platform.startswith("linux"):
            print("        On Ubuntu/Debian run:  sudo apt install python3-venv python3-pip")
        return False
    return True


def choose_work(home):
    cur = home.get("work")
    default = cur or os.path.join(os.path.expanduser("~"), "Documents", "Araknis-NetDiag")
    print(f"\n{BOLD}Working folder{END}")
    print("  Everything the tool saves (the program itself, backups, reports, diagrams and change")
    print("  records) goes into one folder. Press Enter to accept, or type another path.")
    while True:
        try:
            a = input(f"  Working folder [{default}]: ").strip()
        except EOFError:
            a = ""
        p = os.path.abspath(os.path.expanduser(a or default))
        try:
            os.makedirs(p, exist_ok=True)
            t = os.path.join(p, ".write-test")
            open(t, "w").close()
            os.remove(t)
            ok(f"Using {p}")
            return p
        except OSError as e:
            bad(f"Can't write to that folder: {e}")


def install(work):
    prog = os.path.join(work, "program")
    print(f"\n{BOLD}Installing the program into {prog}{END}")
    os.makedirs(prog, exist_ok=True)
    for item in ("netdiag.py", "netdiag", "requirements.txt"):
        s, d = os.path.join(SRC, item), os.path.join(prog, item)
        if os.path.isdir(s):
            if os.path.exists(d):
                shutil.rmtree(d)
            shutil.copytree(s, d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copy2(s, d)
    for doc in ("README.txt",):
        s = os.path.join(PKG, doc)
        if os.path.exists(s):
            shutil.copy2(s, os.path.join(work, doc))
    ok("Program files copied")

    vpy = venv_python(prog)
    if not os.path.exists(vpy):
        print("  Creating a private Python environment (about 20 seconds) ...", flush=True)
        rc, out = run([sys.executable, "-m", "venv", os.path.join(prog, ".venv")], quiet=True)
        if rc != 0 or not os.path.exists(vpy):
            bad("Could not create the Python environment:")
            print(out)
            if sys.platform.startswith("linux"):
                print("        On Ubuntu/Debian run:  sudo apt install python3-venv  and try again.")
            return None
    ok("Private Python environment ready")

    print("  Installing the SSH library (paramiko) - needs an internet connection ...", flush=True)
    run([vpy, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--upgrade", "pip"], quiet=True)
    rc, out = run([vpy, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                   "-r", os.path.join(prog, "requirements.txt")], quiet=True)
    rc2, out2 = run([vpy, "-c", "import paramiko, sys; print(paramiko.__version__)"], quiet=True)
    if rc2 == 0:
        ok(f"paramiko {out2.strip()} installed and working")
    else:
        bad("paramiko could not be installed, so SSH won't work (Telnet still will).")
        print("        " + (out or out2).strip().replace("\n", "\n        ")[:1200])
        print("        Check the internet connection and run the installer again (choose 'Repair').")
    return prog


def checks_after(prog):
    vpy = venv_python(prog)
    rc, out = run([vpy, os.path.join(prog, "netdiag.py"), "--selftest"], quiet=True)
    if rc == 0:
        ok("Self-test passed")
        return True
    bad("Self-test failed:")
    print(out[-1500:])
    return False


def main():
    args = sys.argv[1:]
    print(f"{BOLD}Araknis Network Diagnostic - setup and launcher{END}")
    home = load_home()
    want = version_of_source()
    prog = home.get("program")
    installed_ok = (prog and os.path.exists(venv_python(prog)) and home.get("installed_version") == want
                    and os.path.exists(os.path.join(prog, "netdiag.py")))
    if installed_ok and "--repair" not in args:
        print(f"  Installed version {want} in {prog}")
        try:
            a = input("  Press Enter to start, or type R to repair / reinstall, W to change the working folder: ").strip().lower()
        except EOFError:
            a = ""
        if a == "r":
            args.append("--repair")
        elif a == "w":
            home["work"] = None
            args.append("--repair")
    if not installed_ok or "--repair" in args:
        if not check_python():
            return 1
        work = choose_work(home) if not home.get("work") or "--repair" in args or not installed_ok else home["work"]
        prog = install(work)
        if not prog:
            return 1
        save_home({"work": work, "program": prog, "installed_version": want})
        if not checks_after(prog):
            return 1
        print(f"\n{GREEN}{BOLD}Setup complete.{END} Starting the tool ...\n")
    vpy = venv_python(prog)
    try:
        return subprocess.call([vpy, os.path.join(prog, "netdiag.py")])
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    rc = main()
    sys.exit(rc or 0)
