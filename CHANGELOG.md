# Changelog

## Unreleased
- Collectors now reuse one authenticated SSH connection per server (with keepalive) and open a new channel per run instead of a full SSH handshake on every poll. Broken or idle connections are replaced transparently; opening the channel is retried once on a fresh connection, so no command runs twice. Connections are closed when the entry is unloaded. `sensor.<name>_ssh_connect_time` reports the handshake time for new connections and the channel-open round trip for reused ones.
- Collector stdout and stderr are now drained concurrently, so a chatty stderr can no longer stall a poll until the command timeout.
- Rate, rolling-average, energy, and process-peak caches are now keyed by host and port, so servers sharing an IP behind NAT no longer mix their values.
- Fixed the reauthentication flow never starting: the base collector dropped the `collection_error_is_auth` flag, so repeated authentication or host-key failures were not recognized.
- Diagnostics now redact MAC addresses.
- Fixed the documented disk I/O entity IDs (`sensor.<name>_disk_i_o_read`/`_disk_i_o_write`).
- Fixed releases shipping a stale `manifest.json` version (e.g. tag `v1.5.12`
  containing `1.4.81`), which made Home Assistant and HACS show an update that
  could never be installed (#210). The release workflow now stamps the version
  from the release tag into the manifest and publishes it as the
  `vserver_ssh_stats.zip` asset that HACS installs (`zip_release`), and the
  automatic version bump on `main` never falls behind the newest release tag.
- Fixed Linux collector aborts caused by normal empty or inactive optional
  probes: iptables hosts with no custom rules, unavailable
  `apt-daily-upgrade`/`dnf-automatic` timers, and empty optional network,
  Fail2ban, certificate, backup, or disk-I/O results now leave the collector
  running and emitting JSON.
- Added an on-demand `vserver_ssh_stats.test_connection` service and matching "Test connection" button per server, and exposed `compose_project`/`compose_service` as attributes on per-container sensors and the container memory-limit binary sensor.
- Added a reauthentication flow triggered after repeated SSH-authentication-specific failures (wrong credentials or host-key mismatch), and Home Assistant Repairs for degraded software RAID, a read-only root filesystem, elevated fail2ban activity, and SMART/NVMe storage failures.
- Added a live SSH connection test when adding or editing a server in the config/options flow: a lightweight command is run over the submitted credentials and pinned host key before the form can be saved, surfacing authentication, host-key mismatch, timeout, and unreachable-host errors immediately instead of only after the entry is created.
- Added optional fail2ban status detection (`binary_sensor.<name>_fail2ban_active`, `sensor.<name>_fail2ban_banned_ips` with a per-jail `jails` attribute) and a matching `--fail2ban` option in `scripts/generate_sudoers_template.py`.
- Added 5-minute rolling average CPU/memory sensors, an optional per-server label (exposed as an attribute on the online binary sensor), an `update.vserver_ssh_stats_update` entity that checks GitHub releases once a day, and example single-host/multi-host Lovelace dashboards under `examples/dashboards/`.
- Added failed SSH login attempt tracking (last 15 minutes) and firewall status detection (active state, backend, and rule count for `ufw`, `firewalld`, `nftables`, and `iptables`) with a new `binary_sensor.<name>_firewall_active` sensor and health-score integration.
- Added `scripts/generate_sudoers_template.py` to generate a least-privilege sudoers snippet for the monitoring user based on selected integration features.
- Fixed package update, package list update, and package upgrade actions for Linux hosts so they no longer mask Linux command failures by falling through to `powershell.exe`; action buttons now reuse detected OS information when configured for auto-detect.
- Fixed the custom command sensor add/edit form for current Voluptuous versions by passing `vol.Strip` as a validator instead of calling it without a value.
- Added a per-server purge-history button that removes recorder history for the host and its integration-owned child-device entities.
- Deferred all initial SSH collectors until Home Assistant has fully started so recorder startup and database migrations are not competing with remote polling.
- Excluded volatile process, container, command-output, timing, and availability details from recorder persistence while keeping them visible as live entity attributes.
- Added scheduled custom command sensors that reuse a configured server connection and provide independent collection intervals, command timeouts, bounded multi-line output, and UI-based add/edit/remove management.
- Added process totals/running/zombie metrics with a per-boot observed peak, TCP/socket/conntrack metrics and capacity warning, software RAID state/rebuild metrics, optional SMART/NVMe device health collection with child devices, and Docker memory-limit utilization/PID/CPU-throttling/disk-usage metrics.
- Hardened the new collectors with partial storage-read reporting, per-command storage timeouts, serial-based storage identities, IPv6 socket accounting, an explicit per-container memory-limit warning, and read-only powercap handling without permission changes.
- Enforced SSH host-key verification with pinned OpenSSH SHA256 fingerprints for collectors and remote actions. Existing servers must be edited once to add trusted fingerprints; missing or changed keys are rejected before authentication.
- Added per-server monitored TCP ports in the UI/options flow and created `port_<port>_open` binary sensors based on reachability from Home Assistant.

## v1.3.1
- Expanded the options flow so existing servers can be edited, added, removed, or fully replaced from the integration gear menu.
- Added configurable SSH connect and collection command timeouts, plus timing sensors for SSH connection and collection duration.
- Fixed root disk usage collection and hardened CPU/memory collection against empty or zero counters.
- Aligned README release references with the manifest version.

## v1.2.28
- Deduplicated zeroconf discovery by assigning a stable unique ID, enabling the ignore button.
- Removed the manifest funding entry to satisfy hassfest validation (donation link remains in the README).

## v1.2.27
- Expanded the README with a services/events overview and donation details.
- Added a funding link so the donation button is visible in Home Assistant.

## v1.2.25
- Handle zeroconf discovery payloads delivered as objects to avoid setup errors when reconfiguring.
- Format container list strings with spaces after commas for readability.

## v1.2.24
- Added a number box input for configuring the update interval during setup and in the options flow.
- Parallelized initial coordinator refreshes to speed up startup when multiple servers are configured.

## v1.2.10
- Dynamically create container CPU and RAM sensors when new Docker containers appear on a monitored server.
- Mark removed containers as unavailable so they disappear automatically after reloading the integration configuration.
- Resolve SSH key paths relative to the Home Assistant config directory, validate that the file exists during setup, and accept
  those relative paths in service calls.
- Document where to store SSH private keys and which path to provide when using the configuration wizard.

## v1.2.9
- Provide service translation strings across all supported languages so hassfest validation passes.
- Document the 1.2.9 release in each README to keep metadata consistent with the manifest.

## v1.2.8
- Align documentation to reference the v1.2.8 release across all languages.
- Fix the screenshots asset directory name so linked images render correctly in HACS.

## v1.2.7
- Added configurable SSH port support to the onboarding flow and stored server definitions.
- Enabled multi-server setup directly from the UI and provided an options flow to edit the list later on.
- Introduced Home Assistant diagnostics support to aid HACS quality requirements.
- Documented sudo requirements for remote actions and added release management guidance.
