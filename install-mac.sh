#!/bin/bash
#
# One-line Mac installer for the Araknis Network Diagnostic:
#   curl -fsSL https://raw.githubusercontent.com/jwheeler188/araknis-netdiag/main/install-mac.sh | bash
#
# Installs the program into ~/Documents/Araknis-NetDiag (or the working folder
# already in use), with its own private Python, and puts "Araknis NetDiag" on
# the Desktop to double-click. No admin password, Homebrew or Xcode tools.
# Run it again to update: sites, backups and reports are left alone.
#
# ND_SRC=/path installs from a local copy instead of GitHub.
#
set -euo pipefail

REPO="jwheeler188/araknis-netdiag"
UV_VERSION="0.14.0"
PY_VERSION="3.12"

main() {
  die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }
  [ "$(uname -s)" = "Darwin" ] || die "this installer is for macOS only."
  [ "$(id -u)" -ne 0 ] || die "please run this without sudo."
  local rt="$HOME/.local/share/araknis-netdiag" icon="$HOME/Desktop/Araknis NetDiag.command" src
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  mkdir -p "$rt" "$TMP/src"

  echo "== 1/3 Downloading the program"
  src="${ND_SRC:-$TMP/src}"
  if [ -z "${ND_SRC:-}" ]; then
    curl -fsSL -o "$TMP/src.tgz" "https://codeload.github.com/$REPO/tar.gz/refs/heads/main" \
      || die "could not download from GitHub. Check the internet connection."
    tar -xzf "$TMP/src.tgz" -C "$src" --strip-components 1
  fi
  [ -f "$src/installer/bootstrap.py" ] || die "the download is incomplete."

  echo "== 2/3 Installing a private Python $PY_VERSION"
  export UV_PYTHON_INSTALL_DIR="$rt/python" UV_CACHE_DIR="$TMP/uv-cache"
  if ! "$rt/uv" --version 2>/dev/null | grep -q " $UV_VERSION"; then
    curl -fsSL -o "$TMP/uv.sh" "https://astral.sh/uv/$UV_VERSION/install.sh" \
      || die "could not download the Python installer."
    UV_UNMANAGED_INSTALL="$rt" sh "$TMP/uv.sh" >"$TMP/uv.log" 2>&1 \
      || { cat "$TMP/uv.log" >&2; die "the Python installer failed."; }
  fi
  "$rt/uv" python install --quiet --no-bin "$PY_VERSION"
  local py
  py="$("$rt/uv" python find --managed-python --no-project "$PY_VERSION")"

  echo "== 3/3 Installing the program (if macOS asks about Documents or Desktop, click OK)"
  "$py" - "$src/installer" "$icon" <<'PY' || die "the program did not install."
import os, shlex, sys
sys.path.insert(0, sys.argv[1])
import bootstrap as b
home = b.load_home()
work = home.get("work") or os.path.join(os.path.expanduser("~"), "Documents", "Araknis-NetDiag")
os.makedirs(work, exist_ok=True)
prog = b.install(work)
if not prog or not b.checks_after(prog):
    sys.exit(1)
if b.run([b.venv_python(prog), "-c", "import paramiko"], quiet=True)[0]:
    sys.exit(1)
b.save_home({"work": work, "program": prog, "installed_version": b.version_of_source()})
os.makedirs(os.path.dirname(sys.argv[2]), exist_ok=True)
with open(sys.argv[2], "w") as f:
    f.write("#!/bin/bash\nclear\ncd %s && exec .venv/bin/python netdiag.py\n" % shlex.quote(prog))
os.chmod(sys.argv[2], 0o755)
print("\nVersion %s is installed. Working folder: %s" % (b.version_of_source(), work))
PY
  echo
  echo "Double-click \"Araknis NetDiag\" on the Desktop to start it."
}

main "$@"
