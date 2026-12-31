# Security Policy

## Supported versions

Security fixes are applied to the latest release on `main`.

## Security model

`termux-cf-adb` is designed so that:

- Wireless ADB is reached only through a local forward bound to `127.0.0.1`
  or `::1`.
- The SSH client uses `ProxyCommand cloudflared access ssh --hostname %h`.
  Port 22 and the ADB port are not published on the public internet.
- Tunnel destinations are taken from validated configuration. The tool does
  not scan ports or probe address ranges.
- Device targets must be loopback or private addresses.

Do not modify generated SSH or tunnel commands to bind `0.0.0.0`, enable
`GatewayPorts`, or expose Termux SSH directly.

## Reporting a vulnerability

Please report security issues privately through GitHub Security Advisories
for this repository, or by opening a private report if that feature is
available. Do not file a public issue that includes exploit details, pairing
codes, private keys, Cloudflare tokens, or real device addresses.

Include:

- A description of the issue and its impact
- Steps to reproduce with placeholder values
- Affected version or commit

You should receive an acknowledgement after the report is reviewed. Please
give maintainers a reasonable window to investigate before any public
disclosure.
