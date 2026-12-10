"""ai/tests 공통: 모든 테스트에서 소켓 연결·DNS 조회를 막는다(실제 외부 호출 방지)."""
import socket

import pytest


@pytest.fixture(autouse=True)
def net_guard(monkeypatch):
    calls: list[str] = []

    def deny(*_args, **_kwargs):
        calls.append("blocked")
        raise OSError("network disabled in ai/tests")
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket.socket, "connect_ex", deny)
    return calls
