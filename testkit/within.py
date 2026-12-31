"""Servers of this kit that no address leads to.

In a combination test only the relay listens on an address. The service and its stand-ins each wait
behind a socket file in the private folder of the test, so nothing can go around the relay.
"""

import socket
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

from omnigate.service.api import Threads


class Within(HTTPConnection):
    """A connection through a socket file. It takes the place of a host and a port."""

    def __init__(self, file, timeout):
        super().__init__("localhost", timeout=timeout)
        self.file = str(file)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.file)


class Behind:
    """A server whose address is a file."""

    address_family = socket.AF_UNIX
    request_queue_size = 128

    def server_bind(self):
        Path(self.server_address).unlink(missing_ok=True)   # from before a restart
        self.socket.bind(self.server_address)
        self.server_name, self.server_port = "localhost", 0

    def get_request(self):
        return self.socket.accept()[0], ("local", 0)        # a file has no address of the other side


class Plain(Behind, ThreadingHTTPServer):
    """For the stand-ins."""


class Whole(Behind, Threads):
    """For the service, with the same way in as over a network."""

    def server_bind(self):
        super().server_bind()
        self.setup_environ()
