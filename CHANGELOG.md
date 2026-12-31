# Changelog

## 0.1.1 - 2026-12-31

- Validate effective SSH configuration and pass the selected config to SSH.
- Avoid stale tunnel reuse when the configured target changes.
- Protect pairing codes from child-process arguments and redact errors.
- Reject occupied ports, clean up failed/interrupted startup, improve diagnostics.
- Add explicit port updates, per-config atomic state, active endpoint status, and
  machine-readable status exit codes.
- Clarify first-time authentication, installation and platform support.
- Add regression tests and macOS continuous integration.

## 0.1.0

- Initial localhost-only wireless ADB CLI.
