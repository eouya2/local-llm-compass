#!/bin/sh
# No secrets in this script, command line, query strings, or shell history.
set -eu
set +x
umask 077
server='@@ORIGIN@@'
case "$(uname -s)" in Darwin) os=macos;; Linux) os=linux;; *) echo 'Unsupported OS; use macOS, Linux or WSL.' >&2; exit 1;; esac
case "$(uname -m)" in arm64|aarch64) arch=arm64;; x86_64|amd64) arch=x86_64;; *) echo 'Unsupported CPU architecture.' >&2; exit 1;; esac
target="$os-$arch"
case "$target" in
@@RUNTIMES@@
*) echo 'No verified installer wheel bundle for this platform.' >&2; exit 1;;
esac
command -v curl >/dev/null && command -v tar >/dev/null || { echo 'curl and tar are required.' >&2; exit 1; }
base="$HOME/.local/share/llm-compass"
root="$base/agent"
mkdir -p "$base"
[ ! -L "$base" ] && [ ! -L "$root" ] || { echo 'Symlink installation paths are refused.' >&2; exit 1; }
stage=$(mktemp -d "$base/install.XXXXXXXX")
new=0
complete=0
cleanup() { rm -rf "$stage"; if [ "$new" = 1 ] && [ "$complete" = 0 ]; then rm -rf "$root"; fi; }
trap cleanup EXIT HUP INT TERM
fetch() {
  curl -qfsS --max-redirs 0 --connect-timeout 20 --max-time 600 "$1" -o "$2"
  verify "$2" "$3"
}
verify() {
  if command -v shasum >/dev/null; then actual=$(shasum -a 256 "$1"); else actual=$(sha256sum "$1"); fi
  [ "${actual%% *}" = "$2" ] || { echo 'Checksum mismatch; installation stopped.' >&2; exit 1; }
}
if [ -e "$root" ]; then
  [ -f "$root/installed-v1" ] && [ -x "$root/venv/bin/python" ] || { echo 'Existing incomplete installation preserved; inspect its directory before removing it.' >&2; exit 1; }
else
  mkdir "$root"
  new=1
  echo 'Downloading pinned private CPython 3.13.18 runtime...'
  curl -qfsSL --proto '=https' --proto-redir '=https' --max-redirs 5 --connect-timeout 20 --max-time 600 "$runtime_url" -o "$stage/python.tar.gz"
  verify "$stage/python.tar.gz" "$runtime_hash"
  tar -xzf "$stage/python.tar.gz" -C "$root"
  "$root/python/bin/python3.13" -m venv "$root/venv"
  case "$target" in
  macos-arm64)
@@WHEELS_macos-arm64@@
  ;;
  macos-x86_64)
@@WHEELS_macos-x86_64@@
  ;;
  linux-arm64)
@@WHEELS_linux-arm64@@
  ;;
  linux-x86_64)
@@WHEELS_linux-x86_64@@
  ;;
  esac
  "$root/venv/bin/python" -m pip --isolated install --no-index --no-deps --disable-pip-version-check "$stage/"*.whl
  mkdir "$root/jobs"
  : > "$root/installed-v1"
fi
cat > "$stage/install.py" <<'COMPASS_INSTALL_PY'
@@INSTALLER@@
COMPASS_INSTALL_PY
"$root/venv/bin/python" "$stage/install.py" "$server" "$root"
complete=1
echo 'Agent service started. Check the browser for server-confirmed online status.'
echo 'Credentials expire according to server policy (default 1 hour); issue a new install code to reconnect.'
