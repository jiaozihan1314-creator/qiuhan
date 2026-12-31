"""Shared error types for termux-cf-adb."""

from __future__ import annotations


class TermuxCfAdbError(Exception):
    """Base error for recoverable CLI failures."""


class ConfigError(TermuxCfAdbError):
    """Invalid or missing configuration."""


class SshConfigError(TermuxCfAdbError):
    """Invalid SSH config generation or validation."""


class TunnelError(TermuxCfAdbError):
    """Unsafe or invalid SSH tunnel parameters."""


class AdbError(TermuxCfAdbError):
    """ADB invocation or parsing failure."""
