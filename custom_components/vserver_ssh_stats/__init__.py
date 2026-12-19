"""VServer SSH Stats integration for Home Assistant."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
from datetime import UTC, datetime

import paramiko
import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .ssh_security import configure_pinned_host_keys, parse_host_key_fingerprints
from .util import (
    DEFAULT_ACTION_COMMAND_TIMEOUT,
    DEFAULT_COMMAND_ALLOWLIST,
    DEFAULT_COMMAND_TIMEOUT,
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_DOCKER_INTERVAL,
    DEFAULT_HISTORY_RETENTION_DAYS,
    DEFAULT_INTERVAL,
    DEFAULT_PACKAGE_INTERVAL,
    DEFAULT_SLOW_COMMAND_TIMEOUT,
    DEFAULT_STORAGE_INTERVAL,
    ISSUE_SUFFIXES,
    MAX_HISTORY_RETENTION_DAYS,
    is_command_allowed,
    parse_command_allowlist,
    parse_monitored_ports,
    resolve_private_key_path,
)

_LOGGER = logging.getLogger(__name__)

DOMAIN = "vserver_ssh_stats"
PLATFORMS: list[str] = ["sensor", "binary_sensor", "button", "switch", "update"]

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)
SUPPORTED_TARGET_OS = {"auto", "debian", "raspbian", "windows"}
LINUX_TARGET_OS = SUPPORTED_TARGET_OS - {"auto", "windows"}
ACTION_STATUS_EVENT = f"{DOMAIN}_action_status"
REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9_.@-]+$")
DOCKER_RESTART_POLICIES = {"always", "no", "on-failure", "unless-stopped"}


def _normalize_target_os(value: str | None) -> str:
    """Return a safe target OS value."""

    normalized = (value or "auto").strip().lower()
    return normalized if normalized in SUPPORTED_TARGET_OS else "auto"


def _build_os_command_sequence(
    target_os: str,
    linux_cmd: str,
    windows_cmd: str,
) -> list[str]:
    """Return OS commands without cross-OS fallback for explicit profiles."""

    if target_os == "windows":
        return [windows_cmd]
    if target_os in LINUX_TARGET_OS:
        return [linux_cmd]
    return [linux_cmd, windows_cmd]


def _cleanup_empty_device_entries(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove stale empty devices left behind by earlier registry identifiers."""

    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    removed = 0
    try:
        devices = dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    except AttributeError:  # pragma: no cover - compatibility with older HA versions
        devices = [
            device
            for device in device_registry.devices.values()
            if entry.entry_id in device.config_entries
        ]

    for device in devices:
        try:
            entities = er.async_entries_for_device(
                entity_registry,
                device.id,
                include_disabled_entities=True,
            )
        except TypeError:  # pragma: no cover - compatibility with older HA versions
            entities = er.async_entries_for_device(entity_registry, device.id)
        if entities:
            continue
        try:
            device_registry.async_update_device(
                device.id,
                remove_config_entry_id=entry.entry_id,
            )
        except TypeError:  # pragma: no cover - compatibility with older HA versions
            if device.config_entries != {entry.entry_id}:
                continue
            device_registry.async_remove_device(device.id)
        removed += 1

    if removed:
        _LOGGER.info(
            "Removed %s stale empty VServer SSH Stats device registry entr%s",
            removed,
            "y" if removed == 1 else "ies",
        )


def _entity_ids_for_server(
    device_registry,
    entity_registry,
    host: str,
    config_entry_id: str,
) -> list[str]:
    """Return this integration's entity IDs for a host and its child devices."""

    server_device = device_registry.async_get_device(identifiers={(DOMAIN, host)})
    if server_device is None:
        return []

    device_ids = {server_device.id}
    while True:
        child_ids = {
            device.id
            for device in device_registry.devices.values()
            if getattr(device, "via_device_id", None) in device_ids
        }
        new_device_ids = child_ids - device_ids
        if not new_device_ids:
            break
        device_ids.update(new_device_ids)

    return sorted(
        registry_entry.entity_id
        for registry_entry in entity_registry.entities.values()
        if registry_entry.device_id in device_ids
        and registry_entry.config_entry_id == config_entry_id
    )


def _server_context_for_host(
    hass: HomeAssistant,
    host: str,
) -> tuple[str, dict[str, object]] | None:
    """Return config-entry ID and server config for a configured host."""

    for entry_id, entry_data in hass.data.get(DOMAIN, {}).items():
        if not isinstance(entry_data, dict):
            continue
        for server in entry_data.get("servers", []):
            if server.get("host") == host:
                return entry_id, server
    return None


def _use_sudo_for_host(hass: HomeAssistant, host: str) -> bool:
    """Use the configured privilege policy, preserving legacy defaults."""

    context = _server_context_for_host(hass, host)
    return bool(context[1].get("use_sudo", True)) if context else True


def _history_retention_days(value: object) -> int:
    """Return a bounded recorder retention window in days."""

    try:
        days = int(value)
    except (TypeError, ValueError):
        days = DEFAULT_HISTORY_RETENTION_DAYS
    return max(1, min(days, MAX_HISTORY_RETENTION_DAYS))


def _positive_timeout(value: object, default: int) -> int:
    """Return *value* as a positive timeout in seconds."""

    try:
        timeout = int(value)
    except (TypeError, ValueError):
        return default
    return timeout if timeout > 0 else default


def _safe_remote_name(value: object) -> str:
    """Validate a remote service or container identifier."""

    name = str(cv.string(value)).strip()
    if not REMOTE_NAME_RE.match(name):
        raise vol.Invalid("Only letters, numbers, dot, underscore, dash and @ are allowed")
    return name


def _log_line_count(value: object) -> int:
    """Validate log tail line count."""

    return vol.All(vol.Coerce(int), vol.Range(min=1, max=1000))(value)


def _build_update_commands(target_os: str, use_sudo: bool = True) -> list[str]:
    """Return update commands ordered by target OS preference."""

    sudo = "sudo " if use_sudo else ""
    linux_cmd = (
        "if command -v apt-get >/dev/null 2>&1; then "
        f"{sudo}apt-get update && {sudo}apt-get -y upgrade; "
        "elif command -v dnf >/dev/null 2>&1; then "
        f"{sudo}dnf -y upgrade; "
        "elif command -v yum >/dev/null 2>&1; then "
        f"{sudo}yum -y update; "
        "else echo 'No supported package manager found'; fi"
    )
    windows_cmd = (
        "powershell.exe -NoProfile -NonInteractive -Command "
        "\"if (Get-Command winget -ErrorAction SilentlyContinue) { "
        "winget upgrade --all --accept-source-agreements --accept-package-agreements "
        "} else { Write-Output 'winget not available'; exit 1 }\""
    )
    return _build_os_command_sequence(target_os, linux_cmd, windows_cmd)


def _build_package_list_update_commands(target_os: str, use_sudo: bool = True) -> list[str]:
    """Return commands that refresh package metadata without upgrading packages."""

    sudo = "sudo " if use_sudo else ""
    linux_cmd = (
        "if command -v apt-get >/dev/null 2>&1; then "
        f"{sudo}apt-get update; "
        "elif command -v dnf >/dev/null 2>&1; then "
        f"{sudo}dnf -y makecache; "
        "elif command -v yum >/dev/null 2>&1; then "
        f"{sudo}yum -y makecache; "
        "elif command -v pacman >/dev/null 2>&1; then "
        f"{sudo}pacman -Sy --noconfirm; "
        "elif command -v zypper >/dev/null 2>&1; then "
        f"{sudo}zypper --non-interactive refresh; "
        "elif command -v apk >/dev/null 2>&1; then "
        f"{sudo}apk update; "
        "else echo 'No supported package manager found'; exit 1; fi"
    )
    windows_cmd = (
        "powershell.exe -NoProfile -NonInteractive -Command "
        "\"if (Get-Command winget -ErrorAction SilentlyContinue) { "
        "winget source update "
        "} else { Write-Output 'winget not available'; exit 1 }\""
    )
    return _build_os_command_sequence(target_os, linux_cmd, windows_cmd)


def _build_reboot_commands(target_os: str, use_sudo: bool = True) -> list[str]:
    """Return reboot commands ordered by target OS preference."""

    windows_cmd = "shutdown /r /t 0"
    sudo = "sudo " if use_sudo else ""
    linux_cmd = f"{sudo}reboot &"
    return _build_os_command_sequence(target_os, linux_cmd, windows_cmd)


def _build_test_connection_commands(target_os: str) -> list[str]:
    """Return a harmless, read-only command used only to verify SSH connectivity."""

    windows_cmd = (
        "powershell.exe -NoProfile -NonInteractive -Command "
        "\"Write-Output 'vserver_ssh_stats_connection_test'\""
    )
    linux_cmd = "echo vserver_ssh_stats_connection_test"
    return _build_os_command_sequence(target_os, linux_cmd, windows_cmd)


def _build_clear_package_cache_commands(target_os: str, use_sudo: bool = True) -> list[str]:
    """Return commands that clear package manager caches."""

    sudo = "sudo " if use_sudo else ""
    linux_cmd = (
        "if command -v apt-get >/dev/null 2>&1; then "
        f"{sudo}apt-get clean; "
        "elif command -v dnf >/dev/null 2>&1; then "
        f"{sudo}dnf clean all; "
        "elif command -v yum >/dev/null 2>&1; then "
        f"{sudo}yum clean all; "
        "elif command -v pacman >/dev/null 2>&1; then "
        f"{sudo}pacman -Sc --noconfirm; "
        "elif command -v zypper >/dev/null 2>&1; then "
        f"{sudo}zypper clean --all; "
        "elif command -v apk >/dev/null 2>&1; then "
        f"{sudo}apk cache clean; "
        "else echo 'No supported package manager found'; exit 1; fi"
    )
    windows_cmd = (
        "powershell.exe -NoProfile -NonInteractive -Command "
        "\"Write-Output 'Package cache cleanup is not supported on this Windows target'; exit 1\""
    )
    return _build_os_command_sequence(target_os, linux_cmd, windows_cmd)


def _build_restart_service_commands(
    target_os: str, service: str, use_sudo: bool = True,
) -> list[str]:
    """Return commands that restart a service."""

    sudo = "sudo " if use_sudo else ""
    linux_cmd = (
        f"if command -v systemctl >/dev/null 2>&1; then {sudo}systemctl restart {service}; "
        "else echo 'systemctl not available'; exit 1; fi"
    )
    windows_cmd = (
        "powershell.exe -NoProfile -NonInteractive -Command "
        f"\"Restart-Service -Name '{service}' -Force\""
    )
    return _build_os_command_sequence(target_os, linux_cmd, windows_cmd)


def _build_docker_container_commands(
    action: str,
    container: str,
    restore_restart_policy: str | None = None,
    use_sudo: bool = True,
) -> list[str]:
    """Return Docker actions that verify the resulting running state."""

    expected_state = "false" if action == "stop" else "true"

    def _command(docker_command: str) -> str:
        if action == "stop":
            return (
                f"restart_policy=$({docker_command} inspect --format "
                f"'{{{{.HostConfig.RestartPolicy.Name}}}}' {container} 2>/dev/null) "
                "|| exit 1; "
                "case \"$restart_policy\" in "
                "no|always|unless-stopped|on-failure) ;; *) restart_policy=no ;; esac; "
                f"compose_project=$({docker_command} inspect --format "
                f"'{{{{index .Config.Labels \"com.docker.compose.project\"}}}}' "
                f"{container} 2>/dev/null); "
                f"compose_service=$({docker_command} inspect --format "
                f"'{{{{index .Config.Labels \"com.docker.compose.service\"}}}}' "
                f"{container} 2>/dev/null); "
                f"compose_files=$({docker_command} inspect --format "
                f"'{{{{index .Config.Labels \"com.docker.compose.project.config_files\"}}}}' "
                f"{container} 2>/dev/null); "
                f"compose_workdir=$({docker_command} inspect --format "
                f"'{{{{index .Config.Labels \"com.docker.compose.project.working_dir\"}}}}' "
                f"{container} 2>/dev/null); "
                "if [ -n \"$compose_project\" ] && [ -n \"$compose_service\" ] "
                f"&& {docker_command} compose version >/dev/null 2>&1; then "
                "compose_file=${compose_files%%,*}; "
                "if [ -n \"$compose_workdir\" ] && [ -d \"$compose_workdir\" ]; then "
                "cd \"$compose_workdir\" || exit 1; fi; "
                "if [ -n \"$compose_file\" ]; then "
                f"{docker_command} compose -f \"$compose_file\" -p \"$compose_project\" "
                "stop \"$compose_service\" >/dev/null 2>&1 || true; "
                "else "
                f"{docker_command} compose -p \"$compose_project\" "
                "stop \"$compose_service\" >/dev/null 2>&1 || true; fi; fi; "
                "if [ \"$restart_policy\" != \"no\" ]; then "
                f"{docker_command} update --restart=no {container} >/dev/null || exit 1; "
                "fi; "
                f"{docker_command} stop {container} >/dev/null || exit 1; "
                "stable=0; state=true; attempt=0; "
                "while [ \"$attempt\" -lt 10 ]; do "
                "sleep 2; "
                f"state=$({docker_command} inspect --format "
                f"'{{{{.State.Running}}}}' {container} 2>/dev/null) || exit 1; "
                "if [ \"$state\" = \"false\" ]; then "
                "stable=$((stable + 1)); "
                "[ \"$stable\" -ge 2 ] && break; "
                "else "
                "stable=0; "
                f"{docker_command} stop {container} >/dev/null 2>&1 || exit 1; "
                "fi; "
                "attempt=$((attempt + 1)); "
                "done; "
                f"printf 'container={container} running=%s stable_checks=%s "
                "previous_restart_policy=%s compose_project=%s compose_service=%s\\n' "
                '"$state" "$stable" "$restart_policy" "$compose_project" '
                '"$compose_service"; '
                '[ "$state" = "false" ] && [ "$stable" -ge 2 ]'
            )
        restore_policy_command = ""
        if action == "start" and restore_restart_policy:
            restore_policy_command = (
                f" && {docker_command} update "
                f"--restart={restore_restart_policy} {container} >/dev/null"
            )
        return (
            f"{docker_command} {action} {container} >/dev/null && "
            f"state=$({docker_command} inspect --format "
            f"'{{{{.State.Running}}}}' {container} 2>/dev/null) && "
            f"printf 'container={container} running=%s\\n' \"$state\" && "
            f"[ \"$state\" = \"{expected_state}\" ]{restore_policy_command}"
        )

    commands = [_command("docker")]
    if use_sudo:
        commands.append(_command("sudo docker"))
    return commands


def _build_docker_prune_commands(use_sudo: bool = True) -> list[str]:
    """Return commands that prune unused Docker resources."""

    commands = ["docker system prune -f"]
    if use_sudo:
        commands.append("sudo docker system prune -f")
    return commands


def _build_diagnostics_commands() -> list[str]:
    """Return a compact remote diagnostics command."""

    linux_cmd = (
        "printf 'OS: '; "
        "(grep '^PRETTY_NAME' /etc/os-release 2>/dev/null | cut -d= -f2 | tr -d '\"' || uname -sr); "
        "printf '\\nKernel: '; uname -r 2>/dev/null; "
        "printf '\\nUptime: '; (uptime -p 2>/dev/null || uptime 2>/dev/null); "
        "printf '\\nDisk:\\n'; df -h -x tmpfs -x devtmpfs -x squashfs -x overlay 2>/dev/null; "
        "printf '\\nFailed units:\\n'; (systemctl --failed --no-pager 2>/dev/null || true); "
        "printf '\\nDocker:\\n'; "
        "(docker ps --format 'table {{.Names}}\\t{{.Status}}\\t{{.Image}}' 2>/dev/null || true)"
    )
    windows_cmd = (
        "powershell.exe -NoProfile -NonInteractive -Command "
        "\"Get-ComputerInfo | Select-Object OsName,OsVersion,CsName,WindowsVersion | Format-List\""
    )
    return [linux_cmd, windows_cmd]


def _build_tail_logs_commands(
    target_os: str, service: str | None, lines: int, use_sudo: bool = True,
) -> list[str]:
    """Return commands that fetch recent logs."""

    if service:
        linux_cmd = f"journalctl -u {service} -n {lines} --no-pager"
        windows_cmd = (
            "powershell.exe -NoProfile -NonInteractive -Command "
            f"\"Get-EventLog -LogName System -Newest {lines} | Format-Table -AutoSize\""
        )
    else:
        linux_cmd = f"journalctl -n {lines} --no-pager"
        windows_cmd = (
            "powershell.exe -NoProfile -NonInteractive -Command "
            f"\"Get-EventLog -LogName System -Newest {lines} | Format-Table -AutoSize\""
        )
    if use_sudo:
        linux_cmd = f"{linux_cmd} 2>/dev/null || sudo {linux_cmd}"
    return _build_os_command_sequence(target_os, linux_cmd, windows_cmd)


def _exec_ssh_with_fallback(
    client: paramiko.SSHClient,
    commands: list[str],
    command_timeout: int,
) -> tuple[str, bool]:
    """Run commands in order and return the first successful output."""

    last_output = ""
    for command in commands:
        _, stdout, stderr = client.exec_command(command, timeout=command_timeout)
        output = stdout.read().decode() + stderr.read().decode()
        status = stdout.channel.recv_exit_status()
        if status == 0:
            return output, True
        last_output = output
    return last_output, False


def _exec_remote_commands(
    hass: HomeAssistant,
    data: dict,
    commands: list[str],
) -> tuple[str, bool]:
    """Connect via SSH, run command fallbacks, and return output/success."""

    client = paramiko.SSHClient()
    configure_pinned_host_keys(
        client,
        _host_key_fingerprints_for_connection(hass, data),
    )
    connect_timeout = _positive_timeout(data.get("connect_timeout"), DEFAULT_CONNECT_TIMEOUT)
    command_timeout = _positive_timeout(
        data.get("command_timeout"), DEFAULT_ACTION_COMMAND_TIMEOUT
    )
    connect_args = {
        "hostname": data["host"],
        "username": data["username"],
        "port": data.get("port", 22),
        "password": data.get("password"),
        "timeout": connect_timeout,
        "banner_timeout": connect_timeout,
        "auth_timeout": connect_timeout,
    }
    key = resolve_private_key_path(hass, data.get("key"))
    if key:
        connect_args["key_filename"] = key
    client.connect(**{k: v for k, v in connect_args.items() if v})
    try:
        return _exec_ssh_with_fallback(client, commands, command_timeout)
    finally:
        client.close()


def _command_allowlist_for_host(hass: HomeAssistant, host: str) -> list[str]:
    """Return the configured run-command allowlist for *host*."""

    host_rules: list[str] = []
    fallback_rules: list[str] = []
    matched_host = False
    for entry_data in hass.data.get(DOMAIN, {}).values():
        if not isinstance(entry_data, dict):
            continue
        rules = parse_command_allowlist(
            entry_data.get("command_allowlist", DEFAULT_COMMAND_ALLOWLIST)
        )
        if rules:
            fallback_rules.extend(rules)
        if any(server.get("host") == host for server in entry_data.get("servers", [])):
            matched_host = True
            host_rules.extend(rules)
    return host_rules if matched_host else fallback_rules


def _host_key_fingerprints_for_connection(
    hass: HomeAssistant,
    data: dict,
) -> list[str]:
    """Return explicit or configured host-key fingerprints for one connection."""

    explicit = data.get("host_key_fingerprints")
    if explicit:
        return parse_host_key_fingerprints(explicit)

    host = data.get("host")
    port = data.get("port", 22)
    for entry_data in hass.data.get(DOMAIN, {}).values():
        if not isinstance(entry_data, dict):
            continue
        for server in entry_data.get("servers", []):
            if server.get("host") != host or server.get("port", 22) != port:
                continue
            return parse_host_key_fingerprints(server.get("host_key_fingerprints"))

    raise ValueError(
        "SSH host-key verification is required. Configure this server or provide "
        "host_key_fingerprints in the service call."
    )


def _store_action_status(
    hass: HomeAssistant,
    host: str,
    action: str,
    output: str,
    success: bool,
) -> dict[str, object]:
    """Store and announce the latest action result for sensors and automations."""

    payload: dict[str, object] = {
        "host": host,
        "action": action,
        "status": "success" if success else "failed",
        "success": success,
        "output": output,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    status_store = hass.data.setdefault(DOMAIN, {}).setdefault("action_status", {})
    host_store = status_store.setdefault(host, {})
    host_store[action] = payload
    hass.bus.async_fire(ACTION_STATUS_EVENT, payload)
    return payload


def _get_local_ip() -> str:
    """Return the local IP address of the host."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        ip = sock.getsockname()[0]
    except Exception:  # pragma: no cover - best effort
        ip = "127.0.0.1"
    finally:
        sock.close()
    return ip


async def _async_get_local_ip() -> str:
    """Async wrapper to get the local IP."""
    return await asyncio.to_thread(_get_local_ip)


async def _async_get_uptime() -> float:
    """Return system uptime in seconds."""
    def _read_uptime() -> float:
        with open("/proc/uptime", "r", encoding="utf-8") as f:
            return float(f.readline().split()[0])

    return await asyncio.to_thread(_read_uptime)


async def _async_list_ssh_connections() -> list[str]:
    """Return a list of IPs with active SSH sessions."""
    proc = await asyncio.create_subprocess_exec(
        "who",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(stderr.decode().strip())
    connections: list[str] = []
    for line in stdout.decode().splitlines():
        if "(" in line and ")" in line:
            ip = line.split("(")[-1].split(")")[0]
            connections.append(ip)
    return connections


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the VServer SSH Stats integration."""
    _LOGGER.debug("Setting up VServer SSH Stats")

    async def handle_get_local_ip(call: ServiceCall) -> ServiceResponse:
        """Handle service call to fetch the local IP."""
        try:
            ip = await _async_get_local_ip()
        except Exception as err:  # pragma: no cover - best effort
            _LOGGER.error("Failed to fetch local IP: %s", err)
            ip = ""
        hass.bus.async_fire(f"{DOMAIN}_local_ip", {"ip": ip})
        return {"ip": ip}

    async def handle_get_uptime(call: ServiceCall) -> ServiceResponse:
        """Handle service call to fetch system uptime."""
        try:
            uptime = await _async_get_uptime()
        except Exception as err:  # pragma: no cover - best effort
            _LOGGER.error("Failed to fetch uptime: %s", err)
            uptime = 0.0
        hass.bus.async_fire(f"{DOMAIN}_uptime", {"uptime": uptime})
        return {"uptime": uptime}

    async def handle_list_connections(call: ServiceCall) -> ServiceResponse:
        """Handle service call to list active SSH connections."""
        try:
            connections = await _async_list_ssh_connections()
        except Exception as err:  # pragma: no cover - command best effort
            _LOGGER.error("Listing SSH connections failed: %s", err)
            connections = []
        hass.bus.async_fire(f"{DOMAIN}_connections", {"connections": connections})
        return {"connections": connections}

    async def handle_run_command(call: ServiceCall) -> ServiceResponse:
        """Execute an arbitrary command on a server via SSH."""
        data = call.data
        command = data["command"]
        host = data["host"]
        allowlist = _command_allowlist_for_host(hass, host)
        if not is_command_allowed(command, allowlist):
            output = "Command blocked by VServer SSH Stats allowlist"
            _LOGGER.warning("Blocked disallowed SSH command for %s: %s", host, command)
            _store_action_status(hass, host, "run_command", output, False)
            hass.bus.async_fire(
                f"{DOMAIN}_command",
                {"host": host, "output": output, "success": False, "blocked": True},
            )
            return {"output": output, "success": False, "blocked": True}

        def _exec_cmd() -> tuple[str, bool]:
            client = paramiko.SSHClient()
            configure_pinned_host_keys(
                client,
                _host_key_fingerprints_for_connection(hass, data),
            )
            connect_timeout = _positive_timeout(data.get("connect_timeout"), DEFAULT_CONNECT_TIMEOUT)
            command_timeout = _positive_timeout(
                data.get("command_timeout"), DEFAULT_ACTION_COMMAND_TIMEOUT
            )
            connect_args = {
                "hostname": data["host"],
                "username": data["username"],
                "port": data.get("port", 22),
                "password": data.get("password"),
                "timeout": connect_timeout,
                "banner_timeout": connect_timeout,
                "auth_timeout": connect_timeout,
            }
            key = resolve_private_key_path(hass, data.get("key"))
            if key:
                connect_args["key_filename"] = key
            client.connect(**{k: v for k, v in connect_args.items() if v})
            try:
                _, stdout, stderr = client.exec_command(command, timeout=command_timeout)
                output = stdout.read().decode() + stderr.read().decode()
                status = stdout.channel.recv_exit_status()
                return output, status == 0
            finally:
                client.close()

        try:
            output, success = await asyncio.to_thread(_exec_cmd)
        except Exception as err:  # pragma: no cover - best effort
            _LOGGER.error("Command execution failed: %s", err)
            output = str(err) or err.__class__.__name__
            success = False
        _store_action_status(hass, host, "run_command", output, success)
        hass.bus.async_fire(f"{DOMAIN}_command", {"host": host, "output": output, "success": success})
        return {"output": output, "success": success}

    async def _run_remote_action(
        call: ServiceCall,
        action: str,
        commands: list[str],
        event_suffix: str,
    ) -> ServiceResponse:
        """Run a remote action and keep status handling consistent."""

        data = dict(call.data)
        try:
            output, success = await asyncio.to_thread(
                _exec_remote_commands,
                hass,
                data,
                commands,
            )
        except Exception as err:  # pragma: no cover - best effort
            _LOGGER.error("%s failed for %s: %s", action, data.get("host"), err)
            output = str(err)
            success = False
        _store_action_status(hass, data["host"], action, output, success)
        hass.bus.async_fire(
            f"{DOMAIN}_{event_suffix}",
            {"host": data["host"], "output": output, "success": success},
        )
        return {"output": output, "success": success}

    async def handle_refresh(call: ServiceCall) -> ServiceResponse:
        """Request an immediate coordinator refresh for one or all servers."""

        host = call.data.get("host")
        coordinators = []
        for entry_data in hass.data.get(DOMAIN, {}).values():
            if not isinstance(entry_data, dict):
                continue
            for coordinator in entry_data.get("coordinators", []) or []:
                if host and coordinator.server.get("host") != host:
                    continue
                coordinators.append(coordinator)

        if not coordinators:
            output = "No matching coordinator found"
            if host:
                _store_action_status(hass, host, "refresh", output, False)
            return {"refreshed": 0, "success": False, "output": output}

        for coordinator in coordinators:
            if hasattr(coordinator, "force_slow_refresh"):
                coordinator.force_slow_refresh()

        results = await asyncio.gather(
            *(coordinator.async_request_refresh() for coordinator in coordinators),
            return_exceptions=True,
        )
        slow_results = await asyncio.gather(
            *(coordinator.async_wait_for_slow_refresh() for coordinator in coordinators),
            return_exceptions=True,
        )
        results.extend(slow_results)
        success = not any(isinstance(result, Exception) for result in results)
        output = f"Requested refresh for {len(coordinators)} coordinator(s)"
        for coordinator in coordinators:
            _store_action_status(hass, coordinator.server["host"], "refresh", output, success)
        hass.bus.async_fire(
            f"{DOMAIN}_refresh",
            {"host": host, "refreshed": len(coordinators), "success": success},
        )
        return {"refreshed": len(coordinators), "success": success, "output": output}

    async def handle_purge_history_keep_days(call: ServiceCall) -> ServiceResponse:
        """Purge recorder history for one configured server while keeping recent days."""

        host = call.data["host"]
        context = _server_context_for_host(hass, host)
        if context is None:
            output = f"No configured server found for host: {host}"
            _store_action_status(hass, host, "purge_history_keep_days", output, False)
            return {
                "purged": 0,
                "keep_days": None,
                "success": False,
                "output": output,
            }

        config_entry_id, server = context
        keep_days = _history_retention_days(
            call.data.get("keep_days", server.get("history_retention_days"))
        )
        if not hass.services.has_service("recorder", "purge_entities"):
            output = "The Home Assistant recorder service is unavailable"
            _store_action_status(hass, host, "purge_history_keep_days", output, False)
            return {
                "purged": 0,
                "keep_days": keep_days,
                "success": False,
                "output": output,
            }

        entity_ids = _entity_ids_for_server(
            dr.async_get(hass),
            er.async_get(hass),
            host,
            config_entry_id,
        )
        if not entity_ids:
            output = "No entities were found for this server"
            _store_action_status(hass, host, "purge_history_keep_days", output, False)
            return {
                "purged": 0,
                "keep_days": keep_days,
                "success": False,
                "output": output,
            }

        await hass.services.async_call(
            "recorder",
            "purge_entities",
            {"entity_id": entity_ids, "keep_days": keep_days},
            blocking=True,
            context=call.context,
        )
        output = (
            f"Purged recorder history for {len(entity_ids)} entit"
            f"{'y' if len(entity_ids) == 1 else 'ies'}, keeping {keep_days} day"
            f"{'' if keep_days == 1 else 's'}"
        )
        _store_action_status(hass, host, "purge_history_keep_days", output, True)
        hass.bus.async_fire(
            f"{DOMAIN}_purge_history_keep_days",
            {
                "host": host,
                "entity_ids": entity_ids,
                "keep_days": keep_days,
                "purged": len(entity_ids),
                "success": True,
            },
        )
        return {
            "purged": len(entity_ids),
            "keep_days": keep_days,
            "success": True,
            "output": output,
        }

    async def handle_update_package_list(call: ServiceCall) -> ServiceResponse:
        """Refresh package metadata on a server via SSH."""

        target_os = _normalize_target_os(call.data.get("target_os"))
        commands = _build_package_list_update_commands(
            target_os, use_sudo=_use_sudo_for_host(hass, call.data["host"])
        )
        return await _run_remote_action(call, "update_package_list", commands, "update_package_list")

    async def handle_update_packages(call: ServiceCall) -> ServiceResponse:
        """Update packages on a server via SSH."""

        target_os = _normalize_target_os(call.data.get("target_os"))
        commands = _build_update_commands(
            target_os, use_sudo=_use_sudo_for_host(hass, call.data["host"])
        )
        return await _run_remote_action(call, "update_packages", commands, "update_packages")

    async def handle_upgrade_packages(call: ServiceCall) -> ServiceResponse:
        """Upgrade packages on a server via SSH."""

        target_os = _normalize_target_os(call.data.get("target_os"))
        commands = _build_update_commands(
            target_os, use_sudo=_use_sudo_for_host(hass, call.data["host"])
        )
        return await _run_remote_action(call, "upgrade_packages", commands, "upgrade_packages")

    async def handle_reboot_host(call: ServiceCall) -> ServiceResponse:
        """Reboot a server via SSH."""

        target_os = _normalize_target_os(call.data.get("target_os"))
        commands = _build_reboot_commands(
            target_os, use_sudo=_use_sudo_for_host(hass, call.data["host"])
        )
        return await _run_remote_action(call, "reboot_host", commands, "reboot")

    async def handle_test_connection(call: ServiceCall) -> ServiceResponse:
        """Verify SSH connectivity for a server without changing any state."""

        target_os = _normalize_target_os(call.data.get("target_os"))
        commands = _build_test_connection_commands(target_os)
        return await _run_remote_action(call, "test_connection", commands, "test_connection")

    async def handle_restart_service(call: ServiceCall) -> ServiceResponse:
        """Restart one service on a server via SSH."""

        target_os = _normalize_target_os(call.data.get("target_os"))
        commands = _build_restart_service_commands(
            target_os, call.data["service"],
            use_sudo=_use_sudo_for_host(hass, call.data["host"]),
        )
        return await _run_remote_action(call, "restart_service", commands, "restart_service")

    async def handle_docker_container_action(call: ServiceCall, action: str) -> ServiceResponse:
        """Run one Docker container action."""

        host = call.data["host"]
        container_name = call.data["container"]
        restart_policy_store = hass.data.setdefault(DOMAIN, {}).setdefault(
            "docker_restart_policies",
            {},
        )
        policy_key = f"{host}\0{container_name}"
        restore_restart_policy = (
            restart_policy_store.get(policy_key) if action == "start" else None
        )
        commands = _build_docker_container_commands(
            action,
            container_name,
            restore_restart_policy,
            use_sudo=_use_sudo_for_host(hass, host),
        )
        response = await _run_remote_action(
            call,
            f"{action}_docker_container",
            commands,
            f"{action}_docker_container",
        )
        if action == "stop":
            policy_match = re.search(
                r"previous_restart_policy=([A-Za-z-]+)",
                str(response.get("output") or ""),
            )
            if policy_match and policy_match.group(1) in DOCKER_RESTART_POLICIES:
                restart_policy_store[policy_key] = policy_match.group(1)
        elif action == "start" and response.get("success"):
            restart_policy_store.pop(policy_key, None)
        if response.get("success"):
            matching_coordinators = []
            for entry_data in hass.data.get(DOMAIN, {}).values():
                if not isinstance(entry_data, dict):
                    continue
                for coordinator in entry_data.get("coordinators", []) or []:
                    if coordinator.server.get("host") != host:
                        continue
                    coordinator.apply_docker_action_state(container_name, action)
                    matching_coordinators.append(coordinator)
            for coordinator in matching_coordinators:
                hass.async_create_task(coordinator.async_request_docker_refresh())
        return response

    async def handle_start_docker_container(call: ServiceCall) -> ServiceResponse:
        """Start one Docker container."""

        return await handle_docker_container_action(call, "start")

    async def handle_stop_docker_container(call: ServiceCall) -> ServiceResponse:
        """Stop one Docker container."""

        return await handle_docker_container_action(call, "stop")

    async def handle_restart_docker_container(call: ServiceCall) -> ServiceResponse:
        """Restart one Docker container."""

        return await handle_docker_container_action(call, "restart")

    async def handle_prune_docker(call: ServiceCall) -> ServiceResponse:
        """Prune unused Docker resources."""

        return await _run_remote_action(
            call,
            "prune_docker",
            _build_docker_prune_commands(use_sudo=_use_sudo_for_host(hass, call.data["host"])),
            "prune_docker",
        )

    async def handle_clear_package_cache(call: ServiceCall) -> ServiceResponse:
        """Clear package manager caches on a server via SSH."""

        target_os = _normalize_target_os(call.data.get("target_os"))
        commands = _build_clear_package_cache_commands(
            target_os, use_sudo=_use_sudo_for_host(hass, call.data["host"])
        )
        return await _run_remote_action(
            call,
            "clear_package_cache",
            commands,
            "clear_package_cache",
        )

    async def handle_get_server_diagnostics(call: ServiceCall) -> ServiceResponse:
        """Return a compact remote diagnostics report."""

        return await _run_remote_action(
            call,
            "get_server_diagnostics",
            _build_diagnostics_commands(),
            "server_diagnostics",
        )

    async def handle_tail_logs(call: ServiceCall) -> ServiceResponse:
        """Fetch recent logs from the remote host."""

        target_os = _normalize_target_os(call.data.get("target_os"))
        commands = _build_tail_logs_commands(
            target_os,
            call.data.get("service"),
            call.data["lines"],
            use_sudo=_use_sudo_for_host(hass, call.data["host"]),
        )
        return await _run_remote_action(call, "tail_logs", commands, "tail_logs")

    remote_action_schema_fields = {
        vol.Required("host"): cv.string,
        vol.Required("username"): cv.string,
        vol.Optional("password"): cv.string,
        vol.Optional("key"): cv.string,
        vol.Optional("host_key_fingerprints"): cv.string,
        vol.Optional("port", default=22): cv.port,
        vol.Optional("connect_timeout", default=DEFAULT_CONNECT_TIMEOUT): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=300)
        ),
        vol.Optional("command_timeout", default=DEFAULT_ACTION_COMMAND_TIMEOUT): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=3600)
        ),
    }
    os_action_schema_fields = {
        **remote_action_schema_fields,
        vol.Optional("target_os", default="auto"): vol.In(SUPPORTED_TARGET_OS),
    }
    docker_container_schema_fields = {
        **remote_action_schema_fields,
        vol.Required("container"): _safe_remote_name,
    }
    restart_service_schema_fields = {
        **os_action_schema_fields,
        vol.Required("service"): _safe_remote_name,
    }
    tail_logs_schema_fields = {
        **os_action_schema_fields,
        vol.Optional("service"): _safe_remote_name,
        vol.Optional("lines", default=100): _log_line_count,
    }
    purge_history_keep_days_schema_fields = {
        vol.Required("host"): cv.string,
        vol.Optional("keep_days"): vol.All(
            vol.Coerce(int),
            vol.Range(min=1, max=MAX_HISTORY_RETENTION_DAYS),
        ),
    }

    hass.services.async_register(
        DOMAIN,
        "get_local_ip",
        handle_get_local_ip,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "get_uptime",
        handle_get_uptime,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "list_connections",
        handle_list_connections,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "refresh",
        handle_refresh,
        schema=vol.Schema({vol.Optional("host"): cv.string}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "purge_history_keep_days",
        handle_purge_history_keep_days,
        schema=vol.Schema(purge_history_keep_days_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "run_command",
        handle_run_command,
        schema=vol.Schema(
            {
                vol.Required("host"): cv.string,
                vol.Required("username"): cv.string,
                vol.Required("command"): cv.string,
                vol.Optional("password"): cv.string,
                vol.Optional("key"): cv.string,
                vol.Optional("host_key_fingerprints"): cv.string,
                vol.Optional("port", default=22): cv.port,
                vol.Optional("connect_timeout", default=DEFAULT_CONNECT_TIMEOUT): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=300)
                ),
                vol.Optional("command_timeout", default=DEFAULT_ACTION_COMMAND_TIMEOUT): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=3600)
                ),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "update_package_list",
        handle_update_package_list,
        schema=vol.Schema(os_action_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "update_packages",
        handle_update_packages,
        schema=vol.Schema(os_action_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "upgrade_packages",
        handle_upgrade_packages,
        schema=vol.Schema(os_action_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "reboot_host",
        handle_reboot_host,
        schema=vol.Schema(os_action_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "test_connection",
        handle_test_connection,
        schema=vol.Schema(os_action_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "restart_service",
        handle_restart_service,
        schema=vol.Schema(restart_service_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "start_docker_container",
        handle_start_docker_container,
        schema=vol.Schema(docker_container_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "stop_docker_container",
        handle_stop_docker_container,
        schema=vol.Schema(docker_container_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "restart_docker_container",
        handle_restart_docker_container,
        schema=vol.Schema(docker_container_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "prune_docker",
        handle_prune_docker,
        schema=vol.Schema(os_action_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "clear_package_cache",
        handle_clear_package_cache,
        schema=vol.Schema(os_action_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "get_server_diagnostics",
        handle_get_server_diagnostics,
        schema=vol.Schema(os_action_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "tail_logs",
        handle_tail_logs,
        schema=vol.Schema(tail_logs_schema_fields),
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up VServer SSH Stats from a config entry."""
    _LOGGER.debug("Setting up VServer SSH Stats entry")
    data = entry.data
    hass.data.setdefault(DOMAIN, {})
    try:
        servers = json.loads(data.get("servers_json", "[]"))
    except ValueError:  # pragma: no cover - validation handled in flow
        servers = []
    try:
        custom_sensors = json.loads(data.get("custom_sensors_json", "[]"))
    except ValueError:  # pragma: no cover - validation handled in flow
        custom_sensors = []
    for server in servers:
        server["history_retention_days"] = _history_retention_days(
            server.get("history_retention_days")
        )
        key = resolve_private_key_path(hass, server.get("key"))
        if key:
            server["key"] = key
        try:
            server["host_key_fingerprints"] = parse_host_key_fingerprints(
                server.get("host_key_fingerprints")
            )
        except ValueError:
            server["host_key_fingerprints"] = []
        try:
            server["monitored_ports"] = parse_monitored_ports(server.get("monitored_ports"))
        except ValueError:
            server["monitored_ports"] = []
    hass.data[DOMAIN][entry.entry_id] = {
        "interval": data.get("interval") or DEFAULT_INTERVAL,
        "connect_timeout": data.get("connect_timeout") or DEFAULT_CONNECT_TIMEOUT,
        "command_timeout": data.get("command_timeout") or DEFAULT_COMMAND_TIMEOUT,
        "package_interval": data.get("package_interval") or DEFAULT_PACKAGE_INTERVAL,
        "docker_interval": data.get("docker_interval") or DEFAULT_DOCKER_INTERVAL,
        "storage_interval": (
            data.get("storage_interval")
            if data.get("storage_interval") is not None
            else DEFAULT_STORAGE_INTERVAL
        ),
        "slow_command_timeout": data.get("slow_command_timeout")
        or DEFAULT_SLOW_COMMAND_TIMEOUT,
        "command_allowlist": data.get("command_allowlist", DEFAULT_COMMAND_ALLOWLIST),
        "servers": servers,
        "custom_sensors": custom_sensors if isinstance(custom_sensors, list) else [],
    }
    _cleanup_empty_device_entries(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a VServer SSH Stats config entry."""
    _LOGGER.debug("Unloading VServer SSH Stats entry")
    entry_data = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    servers = entry_data.get("servers", [])
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        # Local import: keeps __init__ free of module-level sibling imports.
        from .ssh_pool import connection_pool

        for server in servers:
            host = server.get("host")
            if not host:
                continue
            await hass.async_add_executor_job(
                connection_pool.close_host, host, server.get("port", 22)
            )
            for suffix in ISSUE_SUFFIXES:
                ir.async_delete_issue(hass, DOMAIN, f"{host}_{suffix}")
    return unload_ok
