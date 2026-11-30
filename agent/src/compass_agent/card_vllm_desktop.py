"""Recognize local WSL2 Docker Desktop integration, not remote Unix/TCP forwarders."""
from pathlib import Path
import re
import stat


_DESKTOP = Path('/mnt/wsl/docker-desktop')
_GUEST = _DESKTOP / 'shared-sockets/guest-services'
_PROXY = ('/run/docker-desktop/docker-desktop-user-distro', str(_DESKTOP / 'docker-desktop-user-distro'))
_SOCKET = re.compile(r'/mnt/wsl/(?:docker-desktop-bind-mounts/[A-Za-z0-9][A-Za-z0-9._-]{0,127}/docker\.sock|'
                     r'docker-desktop/shared-sockets/guest-services/docker(?:\.proxy)?\.sock)')


def integration_socket(path):
    return bool(_SOCKET.fullmatch(str(path)))


def safe_os_entry(path):
    """System-owned and not replaceable by unrelated users, including a sticky /mnt/wsl."""
    st = path.lstat()
    return st.st_uid == 0 and (not st.st_mode & 0o022 or stat.S_ISDIR(st.st_mode) and st.st_mode & stat.S_ISVTX)


def _mounts():
    # No shell or mounts discovered via a daemon. The kernel's path fields are octal escaped.
    result = {}
    with open('/proc/self/mountinfo', 'rt', encoding='utf-8') as f:
        for line in f:
            before, after = line.split(' - ', 1)
            dev, root, mount, *opts = before.split()[2:]
            # All recognized names are literal ASCII without escapes. Never unescape input into a path.
            result[mount] = (dev, root, after.split()[0], opts)
    return result


def _mapped_socket(path, mounts):
    """Prove the published socket lives in Desktop's shared WSL mount (or a bind of it)."""
    for key in (path, *path.parents):
        rec = mounts.get(str(key))
        if rec is None:
            continue
        dev, base, fs, _ = rec
        view = Path(base) / path.relative_to(key)
        if fs not in ('tmpfs', 'ext4'):
            return False
        for anchor in (_GUEST, Path('/mnt/wsl')):
            ref = mounts.get(str(anchor))
            if not ref or ref[0] != dev or ref[2] != fs:
                continue
            if not any(opt.startswith('shared:') or opt.startswith('master:') for opt in ref[3]):
                continue
            try:
                return integration_socket(anchor / view.relative_to(ref[1]))
            except ValueError:
                continue
        break
    return False


def local_desktop_peer(path, pid, program):
    """Called only on WSL2, after verifying the socket AND SO_PEERCRED owner are root."""
    if (path != Path('/run/docker.sock') and not integration_socket(path)) or not all(
            safe_os_entry(parent) for parent in path.parents):
        return False
    if pid > 0:
        # Most releases install a local distro service which forwards only to the Desktop VM.
        # Never accept a proxy by process name or daemon-reported `Docker Desktop` alone.
        proc = Path('/proc') / str(pid)
        if proc.stat().st_uid != 0:
            return False
        with (proc/'cmdline').open('rb') as f:
            words = f.read(4097).split(b'\0')
        if len(words) < 3 or words[0] not in [p.encode() for p in _PROXY] or words[1] != b'proxy':
            return False
        actual = Path(program(words[0].decode()))
        try:
            return actual.samefile(proc/'exe')
        except PermissionError:
            # A normal user cannot dereference root's /proc/PID/exe on many kernels.
            # Require kernel-published socket provenance as well as the root-owned argv/path.
            return _mapped_socket(path, _mounts()) or (proc/'comm').read_text().strip() == 'docker-desktop-'
    # A listener in Docker Desktop's sibling PID namespace has no PID in this distro.
    # Accept it ONLY if the kernel maps the socket into Desktop's shared tree.
    return pid == 0 and _mapped_socket(path, _mounts())
