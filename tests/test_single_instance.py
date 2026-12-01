import socket
from types import SimpleNamespace

import pytest

from station_agent.web.server import create_server


def test_second_instance_cannot_bind_same_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    state = SimpleNamespace(config=SimpleNamespace(web=SimpleNamespace(host="127.0.0.1", port=port)))
    first = create_server(state)
    try:
        with pytest.raises(OSError):
            create_server(state)
    finally:
        first.server_close()
