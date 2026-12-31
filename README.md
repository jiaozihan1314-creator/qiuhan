# termux-cf-adb

Lightweight CLI helper for connecting to an Android device's wireless ADB
through a Termux SSH session routed by Cloudflare Tunnel
(`cloudflared access ssh`). ADB stays on localhost. Port 22 and the ADB port
are not published on the public internet.

## Quick Start

On the Android device, run Termux with `sshd` and a Cloudflare Tunnel that
points at the Termux SSH listener (commonly `127.0.0.1:8022`). On the laptop,
install official Google platform-tools, OpenSSH, and `cloudflared`.

```bash
python3 -m pip install termux-cf-adb

termux-cf-adb init-config \
  --hostname ssh.example.com \
  --user u0_a123 \
  --device-ip 127.0.0.1 \
  --device-port 37000 \
  --write-ssh

termux-cf-adb doctor
termux-cf-adb pair --pairing-port 37001 --code 123456
termux-cf-adb connect
termux-cf-adb status
```

Replace the placeholders with values from your own setup. The pairing port and
6-digit code come from Android Wireless debugging. `37000` / `37001` above are
examples only.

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
usually `127.0.0.1`. Use a private LAN address such as `192.168.1.100` only
when Termux must reach ADB on another host on that LAN.

## Installation

Requirements:

- Python 3.10 or newer
- OpenSSH client (`ssh`)
- [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)
- Official Google
  [platform-tools](https://developer.android.com/tools/releases/platform-tools)
  (`adb` 35 or newer)

From a clone of this repository:

```bash
git clone https://github.com/jiaozihan1314-creator/qiuhan.git
cd qiuhan
python3 -m pip install -e .
```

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

Complete Cloudflare Access login in a browser if `cloudflared` asks for it
before the first SSH connection.

### `pair`

Wireless debugging uses a separate pairing port. `pair` opens a temporary
localhost forward, runs `adb pair 127.0.0.1:<local_pair_port>`, then closes
the temporary tunnel.

```bash
termux-cf-adb pair --pairing-port 37001 --code 123456
```

If `--code` is omitted and stdin is a TTY, the CLI prompts for the code.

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

### `status`

Shows whether the tunnel process is running, whether the local port is open
on `127.0.0.1`, and the current `adb devices` list.

```bash
termux-cf-adb status
```

### `benchmark`

Measures `adb shell` round-trip latency over the localhost serial:

```bash
termux-cf-adb benchmark --count 5
```

### `doctor`

Checks for `ssh`, `cloudflared`, `adb`, the config file, and the managed SSH
Host block. It also warns when `adb` is older than platform-tools 35.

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

Keep Cloudflare Access policies tight, protect the Termux SSH key, and turn
wireless debugging off when you are not using it.

## Configuration

Default config path: `~/.config/termux-cf-adb/config.json`

| Key | Example | Meaning |
| --- | --- | --- |
| `hostname` | `ssh.example.com` | Cloudflare Access SSH hostname |
| `ssh_user` | `u0_a123` | Termux SSH username |
| `host_alias` | `termux-phone` | `Host` alias written to SSH config |
| `device_ip` | `127.0.0.1` | ADB address as seen from Termux |
| `device_port` | `37000` | Wireless debugging connect port |
| `local_port` | `5555` | Laptop localhost port for `adb connect` |
| `local_pair_port` | `5556` | Laptop localhost port used only while pairing |
| `identity_file` | `~/.ssh/id_ed25519` | Optional SSH identity |

Override paths with `--config`, `--ssh-config`, `TERMUX_CF_ADB_HOME`,
`TERMUX_CF_ADB_CONFIG`, or `TERMUX_CF_ADB_SSH_CONFIG`.

## Development

```bash
python3 -m pip install -e ".[dev]"
python -m pytest
```

CI runs `pytest` on Python 3.10, 3.11, and 3.12.

## License

MIT License. Copyright (c) 2026 Han Qiu. See [LICENSE](LICENSE).
