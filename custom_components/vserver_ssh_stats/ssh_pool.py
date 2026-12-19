"""Reusable SSH connections for the periodic collector runs.

Opening a fresh SSH connection for every poll costs a full key exchange and
authentication on both sides and adds a log line on the target host each time.
The pool keeps one authenticated connection per server and opens a new
channel on it for every collector run. Stale or broken connections are
replaced transparently: opening the channel is retried once on a fresh
connection, so no remote command is executed twice.

The module deliberately has no Home Assistant or Paramiko imports so it can be
unit tested in isolation; the caller supplies a ``connect`` factory.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Hashable

_LOGGER = logging.getLogger(__name__)

DEFAULT_IDLE_TIMEOUT = 15 * 60.0
DEFAULT_KEEPALIVE_INTERVAL = 30

# The password digest only has to tell credential sets apart inside this
# process, so a random per-process salt with a key-derivation function is
# enough: the digest is useless outside the running instance.
_PASSWORD_DIGEST_SALT = secrets.token_bytes(16)
_PASSWORD_DIGEST_ITERATIONS = 20_000


def _password_digest(password: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        _PASSWORD_DIGEST_SALT,
        _PASSWORD_DIGEST_ITERATIONS,
    ).hex()


def build_connection_key(
    host: str,
    port: int,
    username: str,
    password: str | None,
    key: str | None,
    host_key_fingerprints: object,
) -> tuple[Hashable, ...]:
    """Return a pool key that changes whenever the credentials change.

    The password is only stored as a salted PBKDF2 digest, so the key never
    holds a secret.
    """

    password_digest = _password_digest(password) if password else None
    return (
        str(host),
        int(port),
        str(username),
        password_digest,
        key or None,
        repr(host_key_fingerprints),
    )


@dataclass
class _PooledConnection:
    client: Any
    last_used: float
    in_use: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


def _transport_is_active(client: Any) -> bool:
    try:
        transport = client.get_transport()
    except Exception:  # noqa: BLE001 - any failure means unusable
        return False
    return bool(transport is not None and transport.is_active())


def _close_quietly(client: Any) -> None:
    try:
        client.close()
    except Exception:  # noqa: BLE001 - closing is best effort
        _LOGGER.debug("Ignoring error while closing pooled SSH connection", exc_info=True)


class SSHConnectionPool:
    """Thread-safe pool holding one SSH connection per server/credential set."""

    def __init__(
        self,
        idle_timeout: float = DEFAULT_IDLE_TIMEOUT,
        keepalive_interval: int = DEFAULT_KEEPALIVE_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._idle_timeout = idle_timeout
        self._keepalive_interval = keepalive_interval
        self._clock = clock
        self._lock = threading.Lock()
        self._connections: dict[tuple[Hashable, ...], _PooledConnection] = {}
        self._connect_locks: dict[tuple[Hashable, ...], threading.Lock] = {}
        self._retired: dict[int, tuple[Any, int]] = {}

    def __len__(self) -> int:
        with self._lock:
            return len(self._connections)

    def _evict_idle_locked(self, now: float) -> list[Any]:
        stale: list[Any] = []
        for pool_key, pooled in list(self._connections.items()):
            if pooled.in_use:
                continue
            if now - pooled.last_used > self._idle_timeout or not _transport_is_active(
                pooled.client
            ):
                stale.append(pooled.client)
                del self._connections[pool_key]
        return stale

    def _checkout_existing(self, pool_key: tuple[Hashable, ...]) -> Any | None:
        now = self._clock()
        with self._lock:
            stale = self._evict_idle_locked(now)
            pooled = self._connections.get(pool_key)
            if pooled is not None:
                pooled.in_use += 1
                pooled.last_used = now
        for client in stale:
            _close_quietly(client)
        return pooled.client if pooled is not None else None

    def _connect_new(
        self,
        pool_key: tuple[Hashable, ...],
        connect: Callable[[], Any],
    ) -> Any:
        with self._lock:
            connect_lock = self._connect_locks.setdefault(pool_key, threading.Lock())
        with connect_lock:
            # Another thread may have connected while this one was waiting.
            existing = self._checkout_existing(pool_key)
            if existing is not None:
                return existing
            client = connect()
            try:
                transport = client.get_transport()
                if transport is not None and self._keepalive_interval:
                    transport.set_keepalive(self._keepalive_interval)
            except Exception:  # noqa: BLE001 - keepalive is optional
                _LOGGER.debug("Unable to enable SSH keepalive", exc_info=True)
            with self._lock:
                previous = self._connections.get(pool_key)
                if previous is not None:
                    self._retire_locked(pool_key, previous.client)
                self._connections[pool_key] = _PooledConnection(
                    client=client, last_used=self._clock(), in_use=1
                )
            if previous is not None and not previous.in_use:
                _close_quietly(previous.client)
            return client

    def open_channel(
        self,
        pool_key: tuple[Hashable, ...],
        connect: Callable[[], Any],
    ) -> tuple[Any, Any, float, bool]:
        """Return ``(client, channel, latency_ms, reused)`` for one command.

        ``latency_ms`` is the SSH handshake time for new connections and the
        channel-open round trip for reused ones. Callers must hand the client
        back via :meth:`release` (or :meth:`discard` after a failure).
        """

        client = self._checkout_existing(pool_key)
        if client is not None:
            started = self._clock()
            try:
                channel = client.get_transport().open_session()
                return client, channel, (self._clock() - started) * 1000, True
            except Exception as err:  # noqa: BLE001 - fall back to a new connection
                _LOGGER.debug(
                    "Pooled SSH connection to %s:%s unusable, reconnecting: %s",
                    pool_key[0],
                    pool_key[1],
                    err,
                )
                self.discard(pool_key, client)

        started = self._clock()
        client = self._connect_new(pool_key, connect)
        connected = self._clock()
        try:
            channel = client.get_transport().open_session()
        except Exception:
            self.discard(pool_key, client)
            raise
        return client, channel, (connected - started) * 1000, False

    def _finish_use_locked(self, pool_key: tuple[Hashable, ...], client: Any) -> bool:
        """Decrement usage; return True when the caller must close ``client``."""

        pooled = self._connections.get(pool_key)
        if pooled is not None and pooled.client is client:
            pooled.in_use = max(0, pooled.in_use - 1)
            pooled.last_used = self._clock()
            return False
        retired = self._retired.get(id(client))
        if retired is not None and retired[0] is client:
            remaining = retired[1] - 1
            if remaining > 0:
                self._retired[id(client)] = (client, remaining)
                return False
            del self._retired[id(client)]
        return True

    def _retire_locked(self, pool_key: tuple[Hashable, ...], client: Any) -> None:
        """Remove ``client`` from the pool, keeping it open for other users."""

        pooled = self._connections.get(pool_key)
        if pooled is not None and pooled.client is client:
            del self._connections[pool_key]
            if pooled.in_use:
                self._retired[id(client)] = (client, pooled.in_use)

    def release(self, pool_key: tuple[Hashable, ...], client: Any) -> None:
        """Return a healthy connection to the pool."""

        with self._lock:
            must_close = self._finish_use_locked(pool_key, client)
        if must_close:
            _close_quietly(client)

    def discard(self, pool_key: tuple[Hashable, ...], client: Any) -> None:
        """Drop a connection that failed or may be wedged.

        Commands still running on it from other threads are allowed to
        finish; the connection is closed once the last user is done.
        """

        with self._lock:
            self._retire_locked(pool_key, client)
            must_close = self._finish_use_locked(pool_key, client)
        if must_close:
            _close_quietly(client)

    def close_host(self, host: str, port: int | None = None) -> None:
        """Close all pooled connections for a host (optionally one port)."""

        with self._lock:
            matching = [
                pool_key
                for pool_key in self._connections
                if pool_key[0] == host and (port is None or pool_key[1] == int(port))
            ]
            clients = []
            for pool_key in matching:
                pooled = self._connections[pool_key]
                self._retire_locked(pool_key, pooled.client)
                if not pooled.in_use:
                    clients.append(pooled.client)
        for client in clients:
            _close_quietly(client)

    def close_all(self) -> None:
        """Close every pooled connection."""

        with self._lock:
            clients = []
            for pool_key, pooled in list(self._connections.items()):
                self._retire_locked(pool_key, pooled.client)
                if not pooled.in_use:
                    clients.append(pooled.client)
        for client in clients:
            _close_quietly(client)


connection_pool = SSHConnectionPool()
