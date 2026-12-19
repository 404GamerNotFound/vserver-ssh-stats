# VServer SSH Stats - Home Assistant Integration

[![Stars](https://img.shields.io/github/stars/404GamerNotFound/vserver-ssh-stats?style=for-the-badge&logo=github&logoColor=white&label=Stars&color=blue)](https://github.com/404GamerNotFound/vserver-ssh-stats/stargazers)
[![Sponsors](https://img.shields.io/github/sponsors/404GamerNotFound?style=for-the-badge&logo=github&logoColor=white&label=Sponsors&color=blue)](https://github.com/sponsors/404GamerNotFound)
[![PayPal](https://img.shields.io/badge/PayPal-ME-blue?style=for-the-badge&logo=paypal&logoColor=white)](https://www.paypal.com/paypalme/TonyBrueser)
[![Revolut](https://img.shields.io/badge/Revolut-ME-blue?style=for-the-badge&logo=revolut&logoColor=white)](https://revolut.me/tony1995)

[![HACS Default](https://img.shields.io/badge/HACS-Default-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/default)


[Deutsch](README.de.md) | [Español](README.es.md) | [Français](README.fr.md)

![VServer SSH Stats logo](images/logo/logo.png)

## Overview

**VServer SSH Stats** is a Home Assistant custom integration for monitoring remote Linux servers over SSH without installing an agent on the target host.

The integration connects to each configured server via SSH, runs a compact collector script, reads standard system interfaces such as `/proc`, `df`, `systemctl`, `journalctl`, Docker commands, and package-manager metadata, and exposes the result as native Home Assistant entities.

It is intended for vServers, VPS instances, Raspberry Pis, dedicated Linux hosts, and similar machines that can be reached from Home Assistant via SSH. A Windows target profile exists as an experimental fallback with a smaller metric set.

Current integration version: **1.5.22**.

## Highlights

- Agentless monitoring over SSH with password or private-key authentication.
- Multi-server setup from the Home Assistant UI.
- Automatic SSH host discovery on local networks and Zeroconf discovery support.
- Live SSH connection test on add/edit before a server can be saved, catching bad credentials, host keys, or unreachable hosts during setup instead of afterward.
- Per-server options for name, host, SSH port, username, credentials, target OS, monitored TCP ports, history retention days, polling interval, SSH connect timeout, and command timeout.
- Optional free-text server label (for example `prod`, `staging`, `lab`) exposed as an attribute for area-style filtering in dashboards and automations.
- Editable options flow for changing, adding, removing, or fully replacing configured servers.
- Adaptive polling backoff after repeated collection failures.
- Native Home Assistant sensors, binary sensors, action buttons, service responses, and events.
- An `update` entity that checks the GitHub releases feed once a day and reports when a newer integration version is published.
- Scheduled custom command sensors with an independent interval and timeout per sensor.
- Optional `run_command` allowlist with exact matches and prefix rules ending in `*`.
- Device registry MAC address reporting so monitored hosts can be associated with existing network devices, for example UniFi devices, when MAC addresses match.
- Diagnostic entities for metadata and action status so operational sensors remain easier to scan.
- Example Lovelace dashboards for single-host and multi-host setups under `examples/dashboards/`.
- A reauthentication flow that prompts for updated credentials or host-key fingerprint when SSH authentication for a server keeps failing, instead of leaving it silently unavailable.
- Home Assistant Repairs/Issues for degraded software RAID, a read-only root filesystem, elevated fail2ban activity, and SMART/NVMe storage failures, in addition to the corresponding sensors.
- On-demand "Test connection" button and service per server, and `compose_project`/`compose_service` attributes on per-container sensors for Docker Compose stack filtering.

## Collected Metrics

For each configured server, the integration can collect:

- Health status and health score with reason attributes.
- Online state, last seen time, consecutive failures, and active poll interval.
- CPU usage, CPU cores, CPU frequency, load average for 1/5/15 minutes, and a 5-minute rolling CPU average.
- Memory usage, total RAM, swap usage, total swap, and a 5-minute rolling memory average.
- Root disk usage, total detected disk capacity, per-mount total/free sensors, and disk I/O read/write rates.
- Network inbound/outbound throughput.
- Uptime, last boot timestamp, kernel version, operating system version, primary IP, and primary MAC address.
- Temperature and temperature status.
- Power in watts and accumulated energy in kWh when Intel RAPL/powercap data is readable.
- Pending package update count, package list, and security update count.
- Reboot-required state and read-only root filesystem state.
- Docker installation state, running containers, container image/status/ports/health/restart count, unhealthy container count, total restart count, and dynamic per-container CPU/memory sensors.
- Top CPU processes with PID, command, CPU usage, and memory usage attributes.
- Process totals, running and zombie counts, plus the highest count observed during the current boot.
- Established/TIME-WAIT TCP connections, socket usage, and optional conntrack count/capacity utilization.
- Linux software RAID state, degraded/rebuild warnings, rebuild progress, remaining time, and optional `mdadm` details.
- Optional SMART/NVMe health devices with temperature, wear, media errors, sector errors, power-on hours, and explicit partial/error counters.
- Docker memory usage/limits, limit utilization, a per-container limit-reached binary sensor, PID counts, cumulative CPU throttling, and disk usage for images, containers, volumes, and build cache.
- Failed systemd unit count/list and journal error count from the last 15 minutes.
- Failed SSH login attempts in the last 15 minutes, and firewall status (active state, detected backend, and rule count for `ufw`, `firewalld`, `nftables`, or `iptables`).
- Optional fail2ban status: active state and currently banned IP count aggregated across up to 5 jails, with a per-jail breakdown attribute.
- SSH, web server, and VNC capability/status checks.
- User-configured TCP port reachability from Home Assistant, including response time and error attributes.
- SSH connect time, full collection runtime, collection error, and last collection failure state.

## Installation

### HACS

1. Install [HACS](https://hacs.xyz) in Home Assistant.
2. Add `https://github.com/404GamerNotFound/vserver-ssh-stats` as a custom repository of type `Integration`.
3. Search for **VServer SSH Stats** in HACS and install it.
4. Restart Home Assistant.
5. Go to **Settings > Devices & services > Add integration** and search for **VServer SSH Stats**.

![VServer SSH Stats in HACS](images/screenshots/Screenshot5.png)

### Manual

1. Copy `custom_components/vserver_ssh_stats` into your Home Assistant `custom_components` directory.
2. Restart Home Assistant.
3. Add the integration from **Settings > Devices & services**.

## Configuration

The Linux collector supports Bash, dash, and BusyBox ash and runs via `sh`.
LibreELEC does not require a separate Bash installation; disable **Use sudo** when
connecting as its root user. Optional tools that are not installed may leave their
corresponding metrics unavailable.

The integration is configured through the Home Assistant UI. Adding or editing a server performs a real SSH connectivity check (a lightweight `echo` command over the configured credentials and pinned host key) before the form can be submitted, so authentication, host-key, and network problems surface immediately instead of only after the entry is created.

During setup you provide:

- Update interval in seconds. Default: `30`.
- Server name.
- Optional label (for example `prod`, `staging`, `lab`) exposed as a `label` attribute on `binary_sensor.<name>_online` for filtering dashboards and automations by environment.
- Hostname or IP address.
- SSH port. Default: `22`.
- One or more verified OpenSSH `SHA256:` host-key fingerprints.
- SSH username.
- Password or SSH private-key path.
- Target system profile: `auto`, `debian`, `raspbian`, or experimental `windows`. Explicit Linux profiles only run the portable shell collector; Windows only runs PowerShell. Only `auto` tries both. When all attempts fail, the collection error retains each attempt's failure instead of hiding the Linux error behind a PowerShell fallback error.
- **Use sudo** (default: enabled). Disable for root-only systems such as LibreELEC. Built-in Linux actions then run directly as the SSH user, and all collectors skip sudo fallbacks. To change an existing server, select **Edit an existing server** in the integration options. Services and buttons use the saved setting for the target host; user-written commands (`run_command` and custom command sensors) are executed unchanged.
- Optional monitored TCP ports, separated by commas, spaces, semicolons, or line breaks.
- History retention days for the integration's recorder purge helper. Default: `10`.
- Whether to add another server in the same integration entry.

In the integration options you can also configure:

- SSH connect timeout. Default: `10` seconds.
- Collection command timeout. Default: `45` seconds.
- Package metrics interval. Default: `43200` seconds (12 hours).
- Docker metrics interval. Default: `1800` seconds (30 minutes).
- SMART/NVMe storage metrics interval. Default: `3600` seconds; set to `0` to disable.
- Slow collector timeout for package, Docker, and storage metrics. Default: `180` seconds; individual storage tool calls are additionally capped at `20` seconds.
- `run_command` allowlist, one command per line.
- Edit an existing server.
- Add another server.
- Remove a server.
- Replace the full server list.
- Add, edit, or remove custom command sensors.

### Custom command sensors

Open the integration options and select **Add a custom command sensor**. Each sensor defines:

- A sensor name and one existing server.
- The remote shell command to execute.
- A collection interval in seconds (default `3600`, minimum `5`).
- A command timeout in seconds (default `30`, maximum `3600`).

Every custom sensor has its own update coordinator, so a slow daily command does not delay the
normal server poll or another custom sensor. It reuses the selected server's SSH credentials,
port, connect timeout, and pinned host-key fingerprints. Numeric output such as `632` becomes a
numeric sensor state. Text and multi-line output becomes the state when it fits Home Assistant's
255-character state limit; the complete retained output is also available in the `output`
attribute. Output retained by the integration is limited to 16 KiB. A timeout, SSH failure, or
non-zero command exit status marks only that custom sensor unavailable until a later successful
run.

Custom commands are explicitly trusted configuration and are not governed by the ad-hoc
`run_command` allowlist. They run with the selected SSH user's permissions. Prefer a dedicated,
restricted monitoring user and narrowly scoped non-interactive `sudo -n` rules when elevated
read access is required. Cron expressions are not supported; use the per-sensor interval in
seconds.

Private-key paths may be absolute, relative to the Home Assistant configuration directory, or use `~` for the container user's home directory. Relative paths such as `ssh/id_vserver` resolve to `/config/ssh/id_vserver` on Home Assistant OS.

SSH host-key verification is mandatory. Obtain the fingerprints through a trusted channel,
preferably directly on the monitored server:

```bash
for key in /etc/ssh/ssh_host_*_key.pub; do ssh-keygen -lf "$key" -E sha256; done
```

Paste the `SHA256:...` values into the setup form, one per line. A network-side
`ssh-keyscan` can help identify offered keys, but its result must be compared with a
trusted server-side fingerprint before it is pinned. Existing entries created before
host-key pinning must be edited once to add fingerprints; SSH collection remains blocked
until they are configured.

## Entities

Entity IDs depend on the Home Assistant entity registry and the configured server name. The examples below use common IDs with `<name>` as the server slug; Home Assistant may keep older IDs after upgrades or apply local renames.

### Core Sensors

- `sensor.<name>_health_status` - `ok`, `warning`, `critical`, or `offline`; attributes include score and reasons.
- `sensor.<name>_health_score` - Numeric health score from 0 to 100.
- `sensor.<name>_cpu` - CPU usage in percent.
- `sensor.<name>_cpu_5m_average` - Rolling average CPU usage over the trailing 5 minutes.
- `sensor.<name>_memory` - Memory usage in percent.
- `sensor.<name>_memory_5m_average` - Rolling average memory usage over the trailing 5 minutes.
- `sensor.<name>_swap_usage` - Swap usage in percent.
- `sensor.<name>_swap_total` - Total swap in GiB.
- `sensor.<name>_disk` - Root disk usage in percent.
- `sensor.<name>_disk_capacity_total` - Total detected disk capacity in GiB.
- `sensor.<name>_disk_i_o_read` and `sensor.<name>_disk_i_o_write` - Disk I/O rates in B/s.
- `sensor.<name>_network_in` and `sensor.<name>_network_out` - Network throughput in B/s.
- `sensor.<name>_uptime` - Uptime in seconds.
- `sensor.<name>_temperature` - Temperature in °C when available.
- `sensor.<name>_power` - Power in watts when RAPL/powercap data is available.
- `sensor.<name>_energy_total` - Total accumulated energy in kWh.
- `sensor.<name>_load_1`, `sensor.<name>_load_5`, `sensor.<name>_load_15` - Load averages.
- `sensor.<name>_pkg_count` - Pending package update count.
- `sensor.<name>_security_updates` - Pending security update count.
- `sensor.<name>_containers` - Running container summary with detailed container attributes.
- `sensor.<name>_docker_unhealthy_containers` - Number of unhealthy or exited containers.

### Diagnostic Sensors

- `sensor.<name>_ssh_connect_time` - SSH latency in ms: the full handshake time when a new connection is opened, otherwise the channel-open round trip on the reused connection (`ssh_connection_reused` in the coordinator data and diagnostics shows which).
- `sensor.<name>_collection_time` - Fast base collection runtime in ms.
- `sensor.<name>_collection_error` - Last collector error text.
- `sensor.<name>_last_collection_failed` - Whether the last collection failed.
- `sensor.<name>_package_collection_time` - Package metrics collection runtime in ms.
- `sensor.<name>_package_collection_error` - Last package metrics collector error text.
- `sensor.<name>_docker_collection_time` - Docker metrics collection runtime in ms.
- `sensor.<name>_docker_collection_error` - Last Docker metrics collector error text.
- `sensor.<name>_cpu_temperature_status` - `ok`, `warning`, or `critical`.
- `sensor.<name>_ram` - Total RAM in MB.
- `sensor.<name>_cores` - CPU core count.
- `sensor.<name>_cpu_frequency` - CPU frequency in MHz.
- `sensor.<name>_os` - Operating system version.
- `sensor.<name>_last_boot` - Last boot timestamp.
- `sensor.<name>_kernel_version` - Kernel version.
- `sensor.<name>_pkg_list` - First pending package names.
- `sensor.<name>_docker_containers` - Docker installed/running indicator.
- `sensor.<name>_docker_restart_count_total` - Sum of Docker container restart counts.
- `sensor.<name>_top_processes` - Top CPU process summary with process attributes.
- `sensor.<name>_failed_systemd_units` - Failed systemd unit count.
- `sensor.<name>_failed_systemd_units_list` - Failed systemd units with list attributes.
- `sensor.<name>_journal_errors` - Journal errors from the last 15 minutes.
- `sensor.<name>_failed_ssh_logins_15m` - Failed SSH login attempts from the last 15 minutes.
- `sensor.<name>_firewall_backend` - Detected active firewall backend (`ufw`, `firewalld`, `nftables`, `iptables`, or empty when none is active).
- `sensor.<name>_firewall_rules_count` - Rule count reported by the detected firewall backend.
- `sensor.<name>_fail2ban_banned_ips` - Currently banned IP count summed across up to 5 fail2ban jails; a `jails` attribute lists the per-jail breakdown.
- `sensor.<name>_primary_mac` - Primary MAC address.
- `sensor.<name>_primary_ip` - Primary IP address.
- `sensor.<name>_vnc_supported` - VNC status.
- `sensor.<name>_web_server` - HTTP/HTTPS listener status.
- `sensor.<name>_ssh_enabled` - SSH listener status.

### Dynamic Sensors

- `sensor.<name>_disk_<disk>_total` - Per-mount total capacity in GiB.
- `sensor.<name>_disk_<disk>_free` - Per-mount free capacity in GiB.
- `sensor.<name>_container_<container>_cpu` - Per-container CPU usage in percent.
- `sensor.<name>_container_<container>_mem` - Per-container memory usage in percent.

Dynamic disk and container sensors are created when the integration sees new mounts or containers in collected data. Every per-container sensor and the container memory-limit binary sensor expose `compose_project` and `compose_service` attributes (empty when the container was not started with Docker Compose), so dashboards and automations can filter or group containers by their Compose stack.

### Binary Sensors

- `binary_sensor.<name>_online` - Host availability based on successful collection. Attributes include `last_seen`, `consecutive_failures`, `current_poll_interval`, and the optional per-server `label`.
- `binary_sensor.<name>_reboot_required` - Reboot-required flag.
- `binary_sensor.<name>_root_filesystem_read_only` - Root filesystem read-only flag.
- `binary_sensor.<name>_firewall_active` - On when a local firewall backend (`ufw`, `firewalld`, `nftables`, or `iptables`) is detected as active.
- `binary_sensor.<name>_fail2ban_active` - On when `fail2ban-client` responds and reports at least one jail.
- `binary_sensor.<name>_port_<port>_open` - Configured TCP port reachability from Home Assistant.

Port binary sensors expose `host`, `port`, `protocol`, `checked_from`, `response_time_ms`, and `error` attributes.

### Action Status Sensors

Each server gets diagnostic status sensors for the latest result of supported actions:

- Last package metadata refresh.
- Last package update.
- Last package upgrade.
- Last reboot.
- Last manual refresh.
- Last Docker prune.
- Last package cache cleanup.
- Last service restart.
- Last Docker container start/stop/restart.
- Last diagnostics request.
- Last log tail request.

Attributes include `success`, `last_run`, and `output`.

### Update Entity

Each config entry gets one `update.vserver_ssh_stats_update` entity, independent of any monitored server. It checks the GitHub releases feed once every 24 hours and compares the latest published tag against the installed manifest version, exposing `release_url` and `release_summary` attributes. It has no `install` action; use HACS or the manual installation steps above to actually upgrade.

### Buttons

For each server, the integration creates buttons for:

- Refresh now.
- Test connection.
- Update package list.
- Upgrade packages.
- Update packages.
- Prune Docker.
- Clear package cache.
- Reboot host.
- Purge all history.
- Purge old history using the configured retention days.

Buttons use the stored server configuration and call the matching Home Assistant service. "Test connection" runs a harmless read-only command over SSH to confirm reachability and authentication on demand, for example right after changing a firewall rule or DNS record, without waiting for the automatic [reauthentication flow](#reauthentication-and-repairs) to trigger after repeated failures.

The retention-aware history button and service call Home Assistant's `recorder.purge_entities`
with `keep_days` for all entities belonging to the selected server and its child devices. They do
not replace Home Assistant's global recorder retention settings.

## Reauthentication and Repairs

If SSH authentication for a server fails three consecutive polls in a row *and* the failure is specifically an authentication problem (wrong password/key, or an SSH host-key mismatch) rather than a network issue, Home Assistant shows a reauthentication prompt on the integration in **Settings > Devices & services**. It opens a small form for that one server with its current username, host-key fingerprints, password, and key file, runs the same live connection test used when adding or editing a server, and reloads the entry once it succeeds. Other servers on the same config entry keep polling normally while one is waiting for reauthentication. If more than one server needs reauthentication at the same time, only one prompt is shown at a time; fixing it lets the next one surface on its following poll.

The integration also raises Home Assistant Repairs (**Settings > Repairs**) for conditions that are easy to miss in a sensor list:

- Degraded software RAID array.
- Root filesystem mounted read-only. LibreELEC's intentionally read-only SquashFS root is exempt from this repair; its **Root Filesystem Read-only** sensor still reports the actual mount state. Other distributions and filesystem types retain the warning, including read-only ext4 filesystems on loop devices.
- Elevated fail2ban activity (20 or more currently banned IPs).
- A failing SMART/NVMe storage device.

Each repair clears itself automatically once the underlying condition is resolved and reappears if it recurs. These are informational only and do not offer an in-UI fix; follow the repair's description for the recommended remediation on the host.

## Services

The integration registers services under the `vserver_ssh_stats` domain. Services return response data when supported by the installed Home Assistant version and also fire events for automations.

### Local Home Assistant Helper Services

These services run on the Home Assistant host, not on a monitored remote server:

- `vserver_ssh_stats.get_local_ip` - Return Home Assistant's local IP address.
- `vserver_ssh_stats.get_uptime` - Return Home Assistant host uptime in seconds.
- `vserver_ssh_stats.list_connections` - Return active SSH session IPs reported by `who` on the Home Assistant host.
- `vserver_ssh_stats.purge_history_keep_days` - Purge recorder history for a configured server while keeping recent days. Fields: `host`, optional `keep_days`.

### Refresh Service

- `vserver_ssh_stats.refresh` - Request an immediate coordinator refresh for one host or all configured hosts.

Optional field:

- `host` - Hostname or IP. If omitted, all configured servers are refreshed.

### Remote Action Services

These services connect to a remote host over SSH. Common fields are:

- `host` - Hostname or IP address.
- `username` - SSH username.
- `password` - Optional SSH password.
- `key` - Optional SSH private-key path.
- `host_key_fingerprints` - OpenSSH `SHA256:` fingerprints for ad-hoc hosts. May be omitted when `host` and `port` match a configured server with stored pins.
- `port` - SSH port. Default: `22`.
- `connect_timeout` - SSH connect timeout. Default: `10`, maximum `300`.
- `command_timeout` - Remote command timeout. Default: `300` for actions, maximum `3600`.
- `target_os` - For OS actions: `auto`, `debian`, `raspbian`, or `windows`.

Available remote services:

- `vserver_ssh_stats.run_command` - Run an arbitrary SSH command, subject to the configured allowlist.
- `vserver_ssh_stats.update_package_list` - Refresh package metadata.
- `vserver_ssh_stats.update_packages` - Update/upgrade packages with the target OS package manager.
- `vserver_ssh_stats.upgrade_packages` - Update/upgrade packages with the target OS package manager.
- `vserver_ssh_stats.reboot_host` - Reboot the host.
- `vserver_ssh_stats.test_connection` - Verify SSH connectivity with a harmless read-only command, without changing any state on the host. Also available as a "Test connection" button per server.
- `vserver_ssh_stats.restart_service` - Restart one service; requires `service`.
- `vserver_ssh_stats.start_docker_container` - Start one Docker container; requires `container`.
- `vserver_ssh_stats.stop_docker_container` - Stop one Docker container; requires `container`.
- `vserver_ssh_stats.restart_docker_container` - Restart one Docker container; requires `container`.
- `vserver_ssh_stats.prune_docker` - Run `docker system prune -f`.
- `vserver_ssh_stats.clear_package_cache` - Clear package-manager caches.
- `vserver_ssh_stats.get_server_diagnostics` - Return a compact diagnostics report.
- `vserver_ssh_stats.tail_logs` - Return recent journal or system log lines; optional `service`, optional `lines` from 1 to 1000.

Service and container names are validated and may contain letters, numbers, `.`, `_`, `-`, and `@`.

## Events

The integration fires service-specific events such as:

- `vserver_ssh_stats_local_ip`
- `vserver_ssh_stats_uptime`
- `vserver_ssh_stats_connections`
- `vserver_ssh_stats_purge_history_keep_days`
- `vserver_ssh_stats_command`
- `vserver_ssh_stats_refresh`
- `vserver_ssh_stats_update_package_list`
- `vserver_ssh_stats_update_packages`
- `vserver_ssh_stats_upgrade_packages`
- `vserver_ssh_stats_reboot`
- `vserver_ssh_stats_test_connection`
- `vserver_ssh_stats_restart_service`
- `vserver_ssh_stats_start_docker_container`
- `vserver_ssh_stats_stop_docker_container`
- `vserver_ssh_stats_restart_docker_container`
- `vserver_ssh_stats_prune_docker`
- `vserver_ssh_stats_clear_package_cache`
- `vserver_ssh_stats_server_diagnostics`
- `vserver_ssh_stats_tail_logs`

Remote action status updates are also fired as `vserver_ssh_stats_action_status` with `host`, `action`, `status`, `success`, `output`, and `timestamp`.

## Example Dashboard

```yaml
type: vertical-stack
cards:
  - type: gauge
    name: VPS1 CPU
    entity: sensor.vps1_cpu
  - type: gauge
    name: VPS1 Memory
    entity: sensor.vps1_memory
  - type: gauge
    name: VPS1 Health
    entity: sensor.vps1_health_score
  - type: entities
    title: VPS1 Details
    entities:
      - binary_sensor.vps1_online
      - sensor.vps1_health_status
      - sensor.vps1_disk
      - sensor.vps1_network_in
      - sensor.vps1_network_out
      - sensor.vps1_uptime
      - sensor.vps1_temperature
      - sensor.vps1_security_updates
```

Full ready-to-import dashboards are available in [`examples/dashboards/single_host.yaml`](examples/dashboards/single_host.yaml) (one server, gauges plus the 5-minute rolling averages, security, and maintenance buttons) and [`examples/dashboards/multi_host.yaml`](examples/dashboards/multi_host.yaml) (fleet overview across several servers). Replace the `vps1`/`vps2`/`vps3` entity_id prefixes with your own server slugs before use.

## Example Automations and Scripts

Sample alert automations are available in [`examples/automations/health_alerts.yaml`](examples/automations/health_alerts.yaml).

Reusable maintenance scripts are available in [`examples/scripts/maintenance_scripts.yaml`](examples/scripts/maintenance_scripts.yaml). They cover common operations such as uptime checks, SSH session listing, package updates, and reboot actions with confirmation.

Typical automation triggers include:

- `sensor.<name>_health_status` changing to `warning`, `critical`, or `offline`.
- `binary_sensor.<name>_online` turning off.
- `sensor.<name>_security_updates` rising above `0`.
- Disk, memory, CPU, or swap usage crossing your own thresholds.
- `binary_sensor.<name>_port_<port>_open` turning off.
- `vserver_ssh_stats_action_status` reporting a failed maintenance action.

## SSH Key Storage

For Home Assistant OS, place private keys below `/config/ssh/`, for example:

```text
/config/ssh/id_vserver
```

In the integration UI you may enter either:

```text
/config/ssh/id_vserver
```

or:

```text
ssh/id_vserver
```

Always reference the private key file, not the `.pub` public key. For Home Assistant Container or Core installations, any absolute path readable by the Home Assistant process can be used.

## Security Notes

- Prefer SSH private-key authentication over password authentication.
- Verify and pin each server's SSH host-key fingerprints through a trusted channel.
- Use a dedicated monitoring account where possible.
- The Linux collector runs through `sh` and supports Bash, dash, and BusyBox ash (including LibreELEC).
- The collector reads standard system files and runs read-only inspection commands where possible.
- The collector never changes `/proc`, `/sys`, device, or powercap permissions. Metrics that are not readable remain unavailable.
- SMART/NVMe/mdadm fallbacks use only non-interactive `sudo -n` with fixed read-only command forms and a maximum of 20 seconds per tool invocation.
- Docker socket access and `sudo docker` are effectively root-equivalent. Only enable them for a dedicated account when that trust level is acceptable; do not expose that account to untrusted automations.
- Remote maintenance actions use commands such as package-manager updates, Docker operations, service restarts, and reboot. Restrict `sudo` permissions carefully.
- `run_command` is intentionally powerful. Configure the allowlist if you expose it to automations or dashboards.
- Paramiko rejects missing or changed host keys before authentication. Ad-hoc service calls
  must provide `host_key_fingerprints` unless the host and port match a configured server.

Example sudoers rules for a dedicated monitoring user:

```sudoers
# Monitoring user for VServer SSH Stats.
<your-vserver-user> ALL=(root) NOPASSWD: /usr/bin/apt-get update
<your-vserver-user> ALL=(root) NOPASSWD: /usr/bin/apt-get -y upgrade
<your-vserver-user> ALL=(root) NOPASSWD: /sbin/reboot

# Optional read-only storage-health commands. Verify executable paths locally.
<your-vserver-user> ALL=(root) NOPASSWD: /usr/sbin/smartctl -a /dev/*
<your-vserver-user> ALL=(root) NOPASSWD: /usr/sbin/nvme smart-log /dev/*
<your-vserver-user> ALL=(root) NOPASSWD: /usr/sbin/mdadm --detail --export /dev/md*
```

Adjust paths for your distribution. For production systems, keep sudoers entries as narrow as possible and avoid broad wildcard permissions for maintenance commands.

`scripts/generate_sudoers_template.py` generates a snippet like the one above for the features you actually use:

```bash
python3 scripts/generate_sudoers_template.py \
  --user <your-vserver-user> \
  --package-manager apt \
  --reboot \
  --storage-health \
  --firewall-status \
  --service nginx
```

Review the generated paths with `which <tool>` on the target host, validate with `visudo -c -f <file>`, then install as `/etc/sudoers.d/vserver-ssh-stats`. Run `python3 scripts/generate_sudoers_template.py --help` for all available features.

## Requirements

- Home Assistant with custom integrations enabled.
- HACS for the recommended installation path.
- SSH access from Home Assistant to each monitored host.
- Python dependency from the manifest: `paramiko>=3.4.0`.
- Linux target with a POSIX-compatible `sh`, `/proc`, `df`, `awk`, `sed`, `tr`, and optionally `systemctl`, `journalctl`, Docker, and package-manager tools.
- Optional package-manager support: `apt-get`, `dnf`, `yum`, `pacman`, `zypper`, or `apk`.
- Optional storage health support: `smartmontools` (`smartctl`), `nvme-cli`, and `mdadm`. The collector first runs these tools as the SSH user and only then tries passwordless `sudo -n`. Missing tools, inaccessible devices, and partial reads are exposed separately instead of being reported as healthy.

## Release Management

- Current manifest version: **1.5.22**.
- The `Auto Version Bump` workflow increments the patch version on every push to `main` via `scripts/bump_version.py`. It never falls behind the newest stable release tag, so after `v1.5.12` the next bump is `1.5.13`. Use `python scripts/bump_version.py --set X.Y.Z` to set a version manually.
- The release tag is the single source of truth: when a `vX.Y.Z` tag is pushed (or a release is created in the GitHub UI), the `Build and publish release` workflow writes that version into `manifest.json` and attaches `vserver_ssh_stats.zip`, which HACS installs (`zip_release` in `hacs.json`). A manual version edit before tagging is not needed.
- To repair an existing release asset, run the `Build and publish release` workflow manually with the tag as input.
- Add notable changes to [`CHANGELOG.md`](CHANGELOG.md).
- Use [`.github/release_template.md`](.github/release_template.md) for manually drafted GitHub releases so every release keeps the same structure and includes the donation link.
- If you use GitHub's generated release notes, [`.github/release.yml`](.github/release.yml) provides the category format. Keep the support section from the release template in the final release body.
- The `Validate Release Notes` workflow checks published or edited releases and fails when the PayPal donation link is missing.
- Create a Git tag and GitHub release, for example `v1.5.22`, so HACS can track updates reliably.

## Support the Project

If this integration saves you time, you can support development with a donation:

[PayPal - Donate](https://www.paypal.com/paypalme/TonyBrueser)

Thank you for your support.

## License

This project is licensed under the **MIT License**.

## Author

**Tony Brüser**  
Original author and maintainer of this integration.
