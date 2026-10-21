"""
pytest plugin that cuts off network access for the test process.

Loaded with `-p tools.sandbox_plugin` whenever this project runs tests that
a model wrote (tools/generate_tests.py, tools/doc_tests.py). Those tests
are filtered on their syntax first, but a filter can be outwitted; with
this plugin any attempt to open a socket fails, so a generated test can
neither reach the internet nor talk to a local service (Ollama, the app).

Unix-domain sockets stay usable (pytest and multiprocessing rely on them
on some platforms); every IP connection or DNS lookup raises
SandboxNetworkError.
"""

import socket


class SandboxNetworkError(RuntimeError):
    """A generated test tried to use the network."""


_ALLOWED_FAMILIES = {getattr(socket, "AF_UNIX", None)} - {None}


def _blocked(*args, **kwargs):

    raise SandboxNetworkError("network access is disabled while running generated tests")


def install():
    """Patch the socket module; idempotent."""

    if getattr(socket, "_drih_sandboxed", False):

        return

    original_connect = socket.socket.connect

    original_connect_ex = socket.socket.connect_ex

    def connect(self, address):

        if self.family in _ALLOWED_FAMILIES:

            return original_connect(self, address)

        _blocked()

    def connect_ex(self, address):

        if self.family in _ALLOWED_FAMILIES:

            return original_connect_ex(self, address)

        _blocked()

    socket.socket.connect = connect

    socket.socket.connect_ex = connect_ex

    socket.create_connection = _blocked

    socket.getaddrinfo = _blocked

    socket.gethostbyname = _blocked

    socket._drih_sandboxed = True


def pytest_configure(config):

    install()
