# termux-cf-adb

Lightweight CLI helper for connecting to an Android device's wireless ADB
through a Termux SSH session routed by Cloudflare Tunnel
(`cloudflared access ssh`). ADB stays on localhost. Port 22 and the ADB port
are not published on the public internet.

## Quick Start

Run the CLI on Linux or macOS (POSIX); Windows is not currently supported.
On the Android device, run Termux with `sshd` and a Cloudflare Tunnel that
points at the Termux SSH listener (commonly `127.0.0.1:8022`). On the laptop,
install official Google platform-tools, OpenSSH, and `cloudflared`.

For the packaged release, see [PyPI](https://pypi.org/project/termux-cf-adb/). Until the first release is published, install directly from this repository:

```bash
python3 -m pip install git+https://github.com/jiaozihan1314-creator/qiuhan.git
```

Or clone and install editable:

```bash
git clone https://github.com/jiaozihan1314-creator/qiuhan.git
cd qiuhan
python3 -m pip install -e .
```

Use a virtual environment (recommended on externally managed Python installs)
or `pipx install git+https://github.com/jiaozihan1314-creator/qiuhan.git` to
avoid modifying the system Python. Then configure and connect:

```bash
termux-cf-adb init-config \
  --hostname ssh.example.com \
  --user u0_a123 \
  --device-ip 127.0.0.1 \
  --device-port 37000 \
  --write-ssh

termux-cf-adb doctor
# First connection: verify the SSH host fingerprint and authenticate interactively.
ssh termux-phone
# Exit the SSH shell before continuing.
termux-cf-adb pair --pairing-port 37001
termux-cf-adb connect
termux-cf-adb status
termux-cf-adb disconnect
```

Replace the placeholders with values from your own setup. Copy the wireless
debugging **IP address and ports** from the phone's Developer options →
Wireless debugging screen. `127.0.0.1` is only a default; some devices do not
listen on loopback and instead show a LAN address such as `192.168.1.100`.
The pairing port and 6-digit code also come from that screen. `37000` /
`37001` above are examples only.

`pair` prompts for the 6-digit code so it is not stored in shell history.
Avoid `pair --code 123456` on a shared machine.

## Architecture

```mermaid
flowchart LR
    subgraph Laptop
        ADB["adb connect 127.0.0.1:5555"]
        Local["SSH local forward<br/>127.0.0.1:5555"]
        CFClient["cloudflared access ssh"]
    end

    subgraph Cloudflare
        Access["Cloudflare Access"]
        Tunnel["Cloudflare Tunnel"]
    end

    subgraph Phone["Android device"]
        TermuxSSH["Termux sshd"]
        Wireless["Wireless ADB<br/>127.0.0.1:37000"]
    end

    ADB --> Local
    Local --> CFClient
    CFClient --> Access
    Access --> Tunnel
    Tunnel --> TermuxSSH
    TermuxSSH --> Wireless
```

Traffic path:

1. `adb` talks only to `127.0.0.1:<local_port>` on the laptop.
2. `ssh -L 127.0.0.1:<local_port>:<device_ip>:<device_port>` carries that
   connection through the Termux SSH session.
3. OpenSSH reaches Termux with
   `ProxyCommand cloudflared access ssh --hostname %h`.
4. Cloudflare Tunnel delivers SSH to Termux. Termux then reaches wireless ADB
   on the device.

When Termux and wireless debugging run on the same phone, `<device_ip>` is
often `127.0.0.1`, but that default is not universal. Some Android
devices/ROMs do not make Wireless debugging listen on loopback and only bind
the address shown on the Wireless debugging screen (for example
`192.168.1.100`). Always copy the exact `IP:port` from Developer options →
Wireless debugging instead of assuming `127.0.0.1` will work. Use a private
LAN address when Termux must reach ADB on that interface or on another host
on the LAN.

## Installation

Requirements:

- Python 3.10 or newer
- OpenSSH client (`ssh`)
- [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)
- Official Google
  [platform-tools](https://developer.android.com/tools/releases/platform-tools)
  (`adb` 35 or newer)

When a release is available on PyPI, install it with `pip install termux-cf-adb`.
Install the latest development version from GitHub:

```bash
python3 -m pip install git+https://github.com/jiaozihan1314-creator/qiuhan.git
```

From a clone of this repository:

```bash
git clone https://github.com/jiaozihan1314-creator/qiuhan.git
cd qiuhan
python3 -m pip install -e .
```

For a system-managed Python installation, use a virtual environment or pipx.

The package has no third-party runtime dependencies.

Debian or Ubuntu `adb` packages are often older than platform-tools 35.
Wireless debugging on Android 11+ uses TLS certificates, and those older
clients commonly fail to pair or connect. `termux-cf-adb doctor` warns when it
detects that situation.

## Usage

### `init-config`

Writes `~/.config/termux-cf-adb/config.json` and prints the managed SSH block.

```bash
termux-cf-adb init-config \
  --hostname ssh.example.com \
  --user u0_a123 \
  --host-alias termux-phone \
  --device-ip 127.0.0.1 \
  --device-port 37000 \
  --local-port 5555 \
  --write-ssh
```

`--write-ssh` inserts or replaces this block in `~/.ssh/config`:

```sshconfig
# BEGIN termux-cf-adb
Host termux-phone
    HostName ssh.example.com
    User u0_a123
    ProxyCommand cloudflared access ssh --hostname %h
    IdentitiesOnly yes
    ServerAliveInterval 30
    ServerAliveCountMax 3
    ExitOnForwardFailure yes
    GatewayPorts no
# END termux-cf-adb
```

`--device-ip` defaults to `127.0.0.1`. Check the phone's Developer options →
Wireless debugging screen and pass the IP shown there if it is not loopback.
`--device-port` must be the **connect** port from that same screen; wireless
debugging ports rotate and should be updated when they change.

Before the first background connection, run `ssh termux-phone` interactively,
verify the displayed host fingerprint against the phone, and complete any
Cloudflare Access login. Load an encrypted SSH key into your chosen SSH agent
if needed. Exit the SSH shell afterward. For a nondefault SSH config, use
`ssh -F /path/to/config termux-phone`. The CLI's background SSH is noninteractive
and requires an already trusted host key.

`pair`, `connect`, and `doctor` check OpenSSH's effective settings, not just
the presence of a Host alias. Both connection commands pass the selected SSH
configuration to SSH. Conflicting hostname, user, proxy, identity, or extra
forwarding settings are rejected. Keep the selected SSH config dedicated to
this device where possible.

### `set-port`

When Android changes its wireless debugging connect port, enter the new
explicit port from the device screen:

```bash
termux-cf-adb set-port 37002
termux-cf-adb connect
```

Optionally add `--device-ip` if the address changed. No ports are scanned.

### `pair`

Wireless debugging uses a separate pairing port. `pair` opens a temporary
localhost forward, runs `adb pair 127.0.0.1:<local_pair_port>`, then closes
the temporary tunnel.

```bash
termux-cf-adb pair --pairing-port 37001
```

If `--code` is omitted and stdin is a TTY, the CLI prompts for the code with
`getpass`, so the digits are not echoed. Prefer that interactive prompt.
The subprocess receives the pairing code over standard input. Passing
`--code` to this CLI can still leave it in the caller's shell history and
process list; prefer the interactive prompt.

### `connect`

Starts a background SSH tunnel and runs `adb connect` against localhost:

```bash
termux-cf-adb connect
adb -s 127.0.0.1:5555 shell
```

The local forward is always built as:

```text
ssh -N -o ExitOnForwardFailure=yes -o GatewayPorts=no \
  -L 127.0.0.1:5555:127.0.0.1:37000 termux-phone
```

If a previous tunnel is still running, `connect` reuses it only when the
recorded target (`ssh_host`, `local_bind`, `local_port`, `device_ip`,
`device_port`) matches the requested target **and** the live process is still
the same `ssh` tunnel. If the device port, effective SSH hostname, user, identity path, or selected
SSH configuration changed, the old tunnel is not reused. An already occupied
local port is rejected. A newly started tunnel is cleaned up if ADB connection
or startup fails or is interrupted. A reused tunnel is left running with a
warning if ADB connection fails. `connect` overrides are temporary; use
`set-port` for a persistent wireless debugging port change.

### `disconnect` / `stop`

Stops the background SSH tunnel started by `connect`, disconnects ADB from
the local endpoint, and clears `state.json`:

```bash
termux-cf-adb disconnect
termux-cf-adb stop
```

The command verifies that the recorded PID is still the expected `ssh`
process before sending `SIGTERM`. It reports whether the tunnel was stopped,
already dead, or left running because PID verification failed.

### `status`

Shows the recorded tunnel process, active localhost port, and current ADB
devices. The exit code is 0 only when the recorded tunnel is verified,
its local port is open, and its device reports `device`; otherwise it is 1.
Temporary local-port overrides are read from the recorded state.

```bash
termux-cf-adb status
```

### `benchmark`

Measures `adb shell` round-trip latency over the verified active tunnel's localhost serial:

```bash
termux-cf-adb benchmark --count 5
```

### `doctor`

Checks for `ssh`, `cloudflared`, `adb`, the config file, and the managed SSH
Host block. It also warns when `adb` is older than platform-tools 35, and
reminds you to confirm `device_ip` against the Wireless debugging screen
when the configured address is `127.0.0.1`. It also warns about placeholder
hostnames and usernames.

```bash
termux-cf-adb doctor
```

## Security Model

- **No public ADB or SSH listener.** Cloudflare Tunnel is the ingress path.
  The laptop SSH client never needs a public IP or an open port 22 on the
  phone.
- **Localhost-only forwards.** Tunnel commands bind `-L` to `127.0.0.1` or
  `::1`. `GatewayPorts` stays disabled. Binding `0.0.0.0` is rejected.
- **Private device targets only.** `<device_ip>` must be a literal loopback
  or private address such as `127.0.0.1` or `192.168.1.100`. Public addresses
  are refused.
- **No port scanning.** Pairing and connect ports come from configuration or
  explicit CLI flags. The tool does not probe ranges or guess ports.
- **Cloudflare Access in front of SSH.** The managed SSH block uses
  `ProxyCommand cloudflared access ssh --hostname %h` so Access policy still
  applies.
- **Wireless debugging authentication remains in place.** Pairing still
  requires the device's 6-digit code. This tool does not bypass Android
  debugging authorization prompts.
- **Tunnel PIDs are verified before they are signalled.** `disconnect` /
  `stop` inspects the live process command line and refuses to send
  `SIGTERM` if the PID no longer belongs to the recorded `ssh` forward.

Keep Cloudflare Access policies tight, protect the Termux SSH key, and turn
wireless debugging off when you are not using it.

## Configuration

Default config path: `~/.config/termux-cf-adb/config.json`

| Key | Example | Meaning |
| --- | --- | --- |
| `hostname` | `ssh.example.com` | Cloudflare Access SSH hostname |
| `ssh_user` | `u0_a123` | Termux SSH username |
| `host_alias` | `termux-phone` | `Host` alias written to SSH config |
| `device_ip` | `127.0.0.1` | ADB address as seen from Termux. Confirm against the Wireless debugging screen; some devices only listen on a LAN IP such as `192.168.1.100`. |
| `device_port` | `37000` | Wireless debugging connect port |
| `local_port` | `5555` | Laptop localhost port for `adb connect` |
| `local_pair_port` | `5556` | Laptop localhost port used only while pairing |
| `identity_file` | `~/.ssh/id_ed25519` | Optional SSH identity |

Override paths with `--config`, `--ssh-config`, `TERMUX_CF_ADB_HOME`,
`TERMUX_CF_ADB_CONFIG`, or `TERMUX_CF_ADB_SSH_CONFIG`.
State is stored in `state.json` for the default config and in a separate
`state-<hash>.json` for each custom config. Use the same config for `connect`,
`status`, `benchmark`, and `disconnect`; use different localhost ports and
dedicated SSH config files when managing multiple devices. State writes are
atomic.

## Development

```bash
python3 -m pip install -e ".[dev]"
python -m pytest
```

CI runs `pytest` on Linux (Python 3.10–3.12) and macOS (Python 3.12). Unit tests do not establish real-device connectivity.

## License

MIT License. Copyright (c) 2026 Han Qiu. See [LICENSE](LICENSE).
