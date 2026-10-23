"""
pytest plugin that sandboxes a test process running model-written code.

Loaded with `-p tools.sandbox_plugin` whenever this project runs tests or
patched code that a model wrote (tools/generate_tests.py, tools/ai_fix.py).
Those tests are filtered on their syntax first, but a filter can be
outwitted (the security review of 2026-10-23 reached the network through
`_socket` and read ../.env through `pkgutil.get_data`). So this plugin
installs a Python audit hook (PEP 578): the interpreter calls it from C for
every socket, file-open and process event, whichever module triggers it,
and a hook cannot be removed once added.

Refused (SandboxError):
- every network operation except Unix-domain sockets;
- opening any file whose name starts with ".env" (the project's secrets);
- writing, creating, deleting or renaming files outside the temp directory;
- starting processes, unless SANDBOX_ALLOW_SUBPROCESS=1 (tools/ai_fix.py runs
  the whole unit suite, which itself starts git and pytest; their
  environment has no secrets, see ai_fix.test_environment).
"""

import os
import socket
import sys
import tempfile


class SandboxError(RuntimeError):
    """Code under test tried to leave the sandbox."""


# Kept for callers that catch the old name
SandboxNetworkError = SandboxError

_NETWORK_EVENTS = {
    "socket.connect", "socket.bind", "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex",
    "socket.gethostbyaddr", "socket.getnameinfo", "socket.sendto", "socket.sendmsg",
}

_PROCESS_EVENTS = {"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty"}

_WRITE_EVENTS = {"os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.symlink", "os.link", "os.chmod", "os.truncate",
                 "shutil.rmtree", "shutil.move", "shutil.copyfile"}

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def _path(value):

    if isinstance(value, int) or value is None:

        return None

    try:

        return os.path.realpath(os.fsdecode(value))

    except (TypeError, ValueError):

        return None


def _inside(path, root):

    return path == root or path.startswith(root + os.sep)


def make_hook(temp_root, allow_subprocess=False):
    """The audit hook, separated from install() so tests can call it directly."""

    temp_root = os.path.realpath(temp_root)

    def refuse(what):

        raise SandboxError(f"sandbox: {what} is not allowed while running model-written code")

    def hook(event, args):

        if event in _NETWORK_EVENTS:

            sock = args[0] if args else None

            if event in ("socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg") and \
                    getattr(sock, "family", None) == getattr(socket, "AF_UNIX", object()):

                return

            refuse(f"network access ({event})")

        if event in _PROCESS_EVENTS and not allow_subprocess:

            refuse(f"starting a process ({event})")

        if event == "open" and args:

            path = _path(args[0])

            if path is None:

                return

            if os.path.basename(path).startswith(".env"):

                refuse(f"reading {os.path.basename(path)}")

            mode = args[1] if len(args) > 1 else None

            flags = args[2] if len(args) > 2 else 0

            writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or bool((flags or 0) & _WRITE_FLAGS)

            if writing and path != os.devnull and not _inside(path, temp_root):

                refuse(f"writing {path}")

        if event in _WRITE_EVENTS:

            for value in args[:2]:

                path = _path(value)

                if path is not None and not _inside(path, temp_root):

                    refuse(f"changing {path} ({event})")

    return hook


def install():
    """Add the audit hook once per process; idempotent."""

    if getattr(sys, "_drih_sandboxed", False):

        return

    # pytest would otherwise write .pyc files next to the code
    sys.dont_write_bytecode = True

    sys.addaudithook(make_hook(tempfile.gettempdir(), os.environ.get("SANDBOX_ALLOW_SUBPROCESS") == "1"))

    sys._drih_sandboxed = True


def pytest_configure(config):

    install()
