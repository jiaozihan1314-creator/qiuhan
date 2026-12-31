# Contributing

Thanks for helping improve `termux-cf-adb`.

## Development setup

```bash
git clone https://github.com/jiaozihan1314-creator/qiuhan.git
cd qiuhan
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m pytest

The package is not published on PyPI yet. Do not document or rely on
`pip install termux-cf-adb` until that publishing step is done.
```

The runtime uses only the Python standard library. Keep it that way unless a
change is discussed first.

## Guidelines

- Preserve the security model: ADB and SSH local forwards stay on localhost,
  Cloudflare Tunnel remains the only public entry, and the tool must not scan
  ports.
- Use documentation placeholders such as `ssh.example.com`, `u0_a123`,
  `192.168.1.100`, and `37000`. Do not commit real hostnames, usernames, IP
  addresses, ports from a personal device, keys, or tokens.
- Add or update unit tests for CLI behavior, SSH config generation, tunnel
  construction, localhost-only validation, and adb parsing.
- Keep functions small and side-effect free where practical so they can be
  tested without a phone, `cloudflared`, or a live tunnel.

## Pull requests

1. Create a branch from `main`.
2. Make the change and run `python -m pytest`.
3. Describe the user-facing behavior and any security impact in the pull request.

## Reporting bugs

Open an issue with the command you ran, expected behavior, and sanitized
output. Redact hostnames, usernames, pairing codes, and device addresses.
