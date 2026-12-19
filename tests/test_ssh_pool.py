"""Tests for SSH connection reuse and the concurrent collector channel reader."""
from __future__ import annotations

import ast
import importlib.util
import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

INTEGRATION = Path(__file__).parents[1] / "custom_components" / "vserver_ssh_stats"


def _load_pool_module():
    """Import ssh_pool.py directly; it has no package or Paramiko imports."""

    spec = importlib.util.spec_from_file_location("ssh_pool_under_test", INTEGRATION / "ssh_pool.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeTransport:
    def __init__(self, fail_open: bool = False) -> None:
        self.active = True
        self.fail_open = fail_open
        self.keepalive = None
        self.opened = 0

    def is_active(self) -> bool:
        return self.active

    def set_keepalive(self, interval: int) -> None:
        self.keepalive = interval

    def open_session(self) -> str:
        if self.fail_open:
            raise EOFError("connection dropped")
        self.opened += 1
        return f"channel-{self.opened}"


class FakeClient:
    def __init__(self, transport: FakeTransport | None = None) -> None:
        self.transport = transport or FakeTransport()
        self.closed = False

    def get_transport(self) -> FakeTransport:
        return self.transport

    def close(self) -> None:
        self.closed = True
        self.transport.active = False


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


KEY = ("cinema", 22, "root", None, None, "None")


def test_connection_is_reused_between_runs_and_keepalive_enabled() -> None:
    pool_module = _load_pool_module()
    pool = pool_module.SSHConnectionPool(clock=Clock())
    created: list[FakeClient] = []

    def connect() -> FakeClient:
        created.append(FakeClient())
        return created[-1]

    client, channel, _, reused = pool.open_channel(KEY, connect)
    assert (channel, reused) == ("channel-1", False)
    pool.release(KEY, client)
    client_again, channel, _, reused = pool.open_channel(KEY, connect)
    assert client_again is client
    assert (channel, reused) == ("channel-2", True)
    assert len(created) == 1
    assert client.transport.keepalive == pool_module.DEFAULT_KEEPALIVE_INTERVAL


def test_broken_pooled_connection_is_replaced_once() -> None:
    pool = _load_pool_module().SSHConnectionPool(clock=Clock())
    broken = FakeClient()
    fresh = FakeClient()
    clients = iter([broken, fresh])
    client, _, _, _ = pool.open_channel(KEY, lambda: next(clients))
    pool.release(KEY, client)
    broken.transport.fail_open = True

    client, channel, _, reused = pool.open_channel(KEY, lambda: next(clients))

    assert client is fresh and channel == "channel-1" and reused is False
    assert broken.closed is True


def test_connect_errors_propagate_and_nothing_is_pooled() -> None:
    pool = _load_pool_module().SSHConnectionPool(clock=Clock())

    class AuthError(Exception):
        pass

    def connect() -> FakeClient:
        raise AuthError("bad password")

    with pytest.raises(AuthError):
        pool.open_channel(KEY, connect)
    assert len(pool) == 0


def test_idle_and_dead_connections_are_evicted() -> None:
    clock = Clock()
    pool = _load_pool_module().SSHConnectionPool(idle_timeout=60, clock=clock)
    first = FakeClient()
    client, _, _, _ = pool.open_channel(KEY, lambda: first)
    pool.release(KEY, client)
    clock.now = 61
    second = FakeClient()

    client, _, _, reused = pool.open_channel(KEY, lambda: second)

    assert client is second and reused is False
    assert first.closed is True


def test_discard_waits_for_other_users_before_closing() -> None:
    pool = _load_pool_module().SSHConnectionPool(clock=Clock())
    shared = FakeClient()
    user_a, _, _, _ = pool.open_channel(KEY, lambda: shared)
    user_b, _, _, _ = pool.open_channel(KEY, lambda: FakeClient())
    assert user_a is user_b is shared

    pool.discard(KEY, user_a)
    assert shared.closed is False
    assert len(pool) == 0
    pool.release(KEY, user_b)
    assert shared.closed is True


def test_close_host_only_closes_matching_port() -> None:
    pool = _load_pool_module().SSHConnectionPool(clock=Clock())
    other_key = ("cinema", 2222, "root", None, None, "None")
    a = FakeClient()
    b = FakeClient()
    pool.release(KEY, pool.open_channel(KEY, lambda: a)[0])
    pool.release(other_key, pool.open_channel(other_key, lambda: b)[0])

    pool.close_host("cinema", 22)

    assert a.closed is True and b.closed is False
    assert len(pool) == 1


def test_concurrent_first_use_creates_a_single_connection() -> None:
    pool = _load_pool_module().SSHConnectionPool()
    created: list[FakeClient] = []
    lock = threading.Lock()

    def connect() -> FakeClient:
        with lock:
            created.append(FakeClient())
            return created[-1]

    def worker() -> None:
        client, _, _, _ = pool.open_channel(KEY, connect)
        pool.release(KEY, client)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(created) == 1


def test_connection_key_never_contains_the_password() -> None:
    module = _load_pool_module()
    key = module.build_connection_key("h", 22, "u", "s3cret", None, None)
    assert "s3cret" not in repr(key)
    assert key == module.build_connection_key("h", 22, "u", "s3cret", None, None)
    assert key != module.build_connection_key("h", 22, "u", "other", None, None)


class FakeCollectorChannel:
    """Paramiko channel stand-in that interleaves stdout and stderr."""

    def __init__(self, stdout: list[bytes], stderr: list[bytes], status: int = 0) -> None:
        self.stdout = list(stdout)
        self.stderr = list(stderr)
        self.status = status
        self.sent = b""
        self.command = None
        self.write_shutdown = False
        self.closed = False
        self.idle_polls = 0

    def settimeout(self, _timeout: float) -> None:
        pass

    def exec_command(self, command: str) -> None:
        self.command = command

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def shutdown_write(self) -> None:
        self.write_shutdown = True

    def recv_ready(self) -> bool:
        return bool(self.stdout)

    def recv(self, _size: int) -> bytes:
        return self.stdout.pop(0)

    def recv_stderr_ready(self) -> bool:
        return bool(self.stderr)

    def recv_stderr(self, _size: int) -> bytes:
        return self.stderr.pop(0)

    def exit_status_ready(self) -> bool:
        return not self.stdout and not self.stderr

    def recv_exit_status(self) -> int:
        return self.status

    def close(self) -> None:
        self.closed = True


class FakePool:
    def __init__(self, channel: Any) -> None:
        self.channel = channel
        self.released = 0
        self.discarded = 0

    def open_channel(self, _key, _connect):
        return "client", self.channel, 12.5, True

    def release(self, _key, _client) -> None:
        self.released += 1

    def discard(self, _key, _client) -> None:
        self.discarded += 1


def _run_ssh(pool: FakePool, clock_values: list[float] | None = None):
    tree = ast.parse((INTEGRATION / "ssh_collector.py").read_text())
    functions = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in {"_read_collector_channel", "_run_ssh"}
    ]
    ticks = iter(clock_values or [])
    namespace = {
        "Any": Any,
        "Dict": dict,
        "Optional": Any,
        "MAX_COLLECTOR_STDERR": 64 * 1024,
        "socket": socket,
        "contextlib": __import__("contextlib"),
        "paramiko": SimpleNamespace(SSHClient=FakeClient),
        "configure_pinned_host_keys": lambda _client, _fingerprints: None,
        "build_connection_key": lambda *args: args,
        "connection_pool": pool,
        "time": SimpleNamespace(
            monotonic=(lambda: next(ticks)) if clock_values else (lambda: 0.0),
            sleep=lambda _delay: None,
        ),
    }
    exec(compile(ast.Module(body=functions, type_ignores=[]), "<run-ssh>", "exec"), namespace)
    return namespace["_run_ssh"]


def test_run_ssh_streams_script_reads_both_streams_and_releases() -> None:
    channel = FakeCollectorChannel(
        stdout=[b'{"cpu": ', b"5}"], stderr=[b"warning\n"] * 3
    )
    pool = FakePool(channel)

    out, timing = _run_ssh(pool)(
        "cinema", "root", None, None, 22, "sh -s", "echo hi", 10, 45, None
    )

    assert out == '{"cpu": 5}'
    assert channel.command == "sh -s" and channel.sent == b"echo hi"
    assert channel.write_shutdown and channel.closed
    assert timing["connect_time_ms"] == 12.5 and timing["ssh_connection_reused"] is True
    assert (pool.released, pool.discarded) == (1, 0)


def test_run_ssh_without_output_raises_stderr_and_keeps_connection() -> None:
    pool = FakePool(FakeCollectorChannel(stdout=[], stderr=[b"sh: not found"], status=127))

    with pytest.raises(RuntimeError, match="sh: not found"):
        _run_ssh(pool)("cinema", "root", None, None, 22, "sh -s", None, 10, 45, None)
    assert (pool.released, pool.discarded) == (1, 0)


def test_run_ssh_inactivity_timeout_discards_connection() -> None:
    class SilentChannel(FakeCollectorChannel):
        def exit_status_ready(self) -> bool:
            return False

    pool = FakePool(SilentChannel(stdout=[], stderr=[]))
    # started, deadline base, then a poll past the 45 s inactivity timeout.
    run = _run_ssh(pool, clock_values=[0.0, 0.0, 46.0])

    with pytest.raises(TimeoutError, match="45 seconds"):
        run("cinema", "root", None, None, 22, "sh -s", None, 10, 45, None)
    assert (pool.released, pool.discarded) == (0, 1)


def test_async_sample_reports_auth_failures_for_reauth() -> None:
    """Coordinator reauth depends on collection_error_is_auth reaching its data."""

    import asyncio
    import time as real_time
    from unittest.mock import AsyncMock, Mock

    class HostKeyError(Exception):
        pass

    tree = ast.parse((INTEGRATION / "ssh_collector.py").read_text())
    names = {"async_sample", "_safe_int", "_safe_float", "_safe_list",
             "_drop_slow_result_keys", "_temperature_status"}
    nodes = [node for node in tree.body if getattr(node, "name", "") in names]
    slow_keys = next(
        node for node in tree.body if isinstance(node, ast.Assign)
        and any(getattr(target, "id", "") == "SLOW_RESULT_KEYS" for target in node.targets)
    )
    namespace = {
        "asyncio": asyncio, "time": real_time, "_LOGGER": Mock(),
        "DEFAULT_CONNECT_TIMEOUT": 10, "DEFAULT_COMMAND_TIMEOUT": 45,
        "_async_collect_raw": AsyncMock(return_value=(None, {}, HostKeyError("mismatch"))),
        "_async_check_monitored_ports": AsyncMock(return_value=[]),
        "_process_docker_data": lambda data: {},
        "normalize_mac_addresses": lambda value: [],
        "_add_port_check_results": Mock(),
        "paramiko": SimpleNamespace(AuthenticationException=type("AuthError", (Exception,), {})),
        "SSHHostKeyError": HostKeyError,
        **{name: SimpleNamespace(compute=Mock(return_value=None)) for name in (
            "cpu_rolling_average_cache", "mem_rolling_average_cache", "energy_cache",
        )},
    }
    module = ast.Module(body=[
        ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0),
        slow_keys, *nodes,
    ], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), "<auth-flag>", "exec"), namespace)

    result = asyncio.run(namespace["async_sample"]("cinema", "root", None, None, 22))

    assert result["collection_error"] == "mismatch"
    assert result["collection_error_is_auth"] is True
