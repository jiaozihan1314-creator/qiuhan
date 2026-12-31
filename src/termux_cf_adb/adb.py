"""Wrap the official Android platform-tools adb client."""

from __future__ import annotations

import re
import shutil
import statistics
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from termux_cf_adb.errors import AdbError
from termux_cf_adb.tunnel import validate_bind_address, validate_local_port

MIN_PLATFORM_TOOLS_MAJOR = 35
Runner = Callable[..., subprocess.CompletedProcess[str]]

_VERSION_LINE_RE = re.compile(
    r"^Version\s+([0-9]+)(?:\.([0-9]+))?(?:\.([0-9]+))?(?:[-.]([A-Za-z0-9._-]+))?\s*$",
    re.MULTILINE,
)
_BRIDGE_VERSION_RE = re.compile(
    r"Android Debug Bridge version\s+([0-9.]+)", re.IGNORECASE
)
_LATENCY_MS_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*ms\b", re.IGNORECASE)
_DEVICE_LINE_RE = re.compile(r"^(\S+)\s+(device|offline|unauthorized|bootloader|recovery|sideload)\b")


@dataclass(frozen=True)
class AdbVersionInfo:
    raw: str
    bridge_version: str | None
    major: int | None
    minor: int | None
    patch: int | None
    suffix: str | None
    binary_path: str | None = None

    @property
    def version_tuple(self) -> tuple[int, int, int] | None:
        if self.major is None:
            return None
        return (self.major, self.minor or 0, self.patch or 0)

    @property
    def display(self) -> str:
        if self.major is None:
            return self.bridge_version or "unknown"
        parts = [str(self.major), str(self.minor or 0), str(self.patch or 0)]
        text = ".".join(parts)
        if self.suffix:
            return f"{text}-{self.suffix}"
        return text


@dataclass(frozen=True)
class AdbDevice:
    serial: str
    state: str


@dataclass(frozen=True)
class LatencyStats:
    count: int
    min_ms: float
    max_ms: float
    avg_ms: float
    median_ms: float
    samples_ms: tuple[float, ...]


def find_adb(explicit: str | None = None) -> str | None:
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return str(path)
        found = shutil.which(explicit)
        return found
    return shutil.which("adb")


def parse_adb_version(output: str, *, binary_path: str | None = None) -> AdbVersionInfo:
    """Parse ``adb version`` output from platform-tools or distro packages."""
    text = output.strip()
    if not text:
        raise AdbError("adb version output was empty")
    bridge_match = _BRIDGE_VERSION_RE.search(text)
    version_match = _VERSION_LINE_RE.search(text)
    major = minor = patch = None
    suffix = None
    if version_match:
        major = int(version_match.group(1))
        minor = int(version_match.group(2)) if version_match.group(2) else 0
        patch = int(version_match.group(3)) if version_match.group(3) else 0
        suffix = version_match.group(4)
    return AdbVersionInfo(
        raw=text,
        bridge_version=bridge_match.group(1) if bridge_match else None,
        major=major,
        minor=minor,
        patch=patch,
        suffix=suffix,
        binary_path=binary_path,
    )


def is_outdated_adb(info: AdbVersionInfo) -> bool:
    """Wireless debugging TLS certificates need platform-tools 35 or newer."""
    if info.major is None:
        return True
    return info.major < MIN_PLATFORM_TOOLS_MAJOR


def looks_like_system_or_debian_adb(info: AdbVersionInfo) -> bool:
    suffix = (info.suffix or "").lower()
    raw = info.raw.lower()
    path = (info.binary_path or "").lower()
    if "debian" in suffix or "debian" in raw or "ubuntu" in raw:
        return True
    if path in {"/usr/bin/adb", "/usr/lib/android-sdk/platform-tools/adb"}:
        return True
    if path.startswith("/usr/bin/") or path.startswith("/usr/lib/android-sdk/"):
        return True
    return False


def outdated_adb_warning(info: AdbVersionInfo) -> str | None:
    """Return a warning when adb is too old for wireless debugging TLS."""
    if not is_outdated_adb(info):
        return None
    location = info.binary_path or "adb"
    origin = ""
    if looks_like_system_or_debian_adb(info):
        origin = " Debian/system packages often ship an older adb."
    return (
        f"Detected adb {info.display} at {location}.{origin} "
        "Wireless debugging on Android 11+ uses TLS certificates and typically "
        f"requires official Google platform-tools {MIN_PLATFORM_TOOLS_MAJOR} or newer."
    )


def parse_adb_devices(output: str) -> list[AdbDevice]:
    devices: list[AdbDevice] = []
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped or stripped.lower().startswith("list of devices"):
            continue
        match = _DEVICE_LINE_RE.match(stripped)
        if match:
            devices.append(AdbDevice(serial=match.group(1), state=match.group(2)))
    return devices


def parse_latency_ms(text: str) -> float | None:
    match = _LATENCY_MS_RE.search(text)
    if not match:
        return None
    return float(match.group(1))


def parse_latency_samples(values: Sequence[str | float | int]) -> list[float]:
    samples: list[float] = []
    for value in values:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            samples.append(float(value))
            continue
        parsed = parse_latency_ms(str(value))
        if parsed is None:
            raise AdbError(f"could not parse latency sample: {value!r}")
        samples.append(parsed)
    if not samples:
        raise AdbError("no latency samples to parse")
    return samples


def summarize_latencies(samples_ms: Sequence[float]) -> LatencyStats:
    samples = [float(sample) for sample in samples_ms]
    if not samples:
        raise AdbError("no latency samples to summarize")
    if any(sample < 0 for sample in samples):
        raise AdbError("latency samples must be non-negative")
    return LatencyStats(
        count=len(samples),
        min_ms=min(samples),
        max_ms=max(samples),
        avg_ms=sum(samples) / len(samples),
        median_ms=float(statistics.median(samples)),
        samples_ms=tuple(samples),
    )


def localhost_serial(local_port: int, *, bind_address: str = "127.0.0.1") -> str:
    bind = validate_bind_address(bind_address)
    port = validate_local_port(local_port)
    return f"[{bind}]:{port}" if ":" in bind else f"{bind}:{port}"


def _run(
    args: Sequence[str],
    *,
    runner: Runner | None = None,
    timeout: float = 15.0,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    execute = runner or subprocess.run
    try:
        return execute(
            list(args),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            input=input_text,
        )
    except FileNotFoundError as exc:
        raise AdbError(f"adb binary not found: {args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise AdbError(f"adb command timed out: {' '.join(args)}") from exc


def get_adb_version(
    adb_bin: str,
    *,
    runner: Runner | None = None,
) -> AdbVersionInfo:
    result = _run([adb_bin, "version"], runner=runner, timeout=10.0)
    output = (result.stdout or "") + (result.stderr or "")
    if result.returncode != 0 and not output.strip():
        raise AdbError(f"adb version failed with exit code {result.returncode}")
    return parse_adb_version(output, binary_path=adb_bin)


def list_devices(adb_bin: str, *, runner: Runner | None = None) -> list[AdbDevice]:
    result = _run([adb_bin, "devices"], runner=runner, timeout=10.0)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise AdbError(f"adb devices failed: {detail or result.returncode}")
    return parse_adb_devices(result.stdout or "")


def pair_device(
    adb_bin: str,
    *,
    local_port: int,
    code: str,
    bind_address: str = "127.0.0.1",
    runner: Runner | None = None,
) -> str:
    serial = localhost_serial(local_port, bind_address=bind_address)
    pairing_code = code.strip()
    if not re.fullmatch(r"\d{6}", pairing_code):
        raise AdbError("pairing code must be the 6-digit wireless debugging code")
    result = _run(
        [adb_bin, "pair", serial],
        runner=runner,
        timeout=20.0,
        input_text=pairing_code + "\n",
    )
    output = ((result.stdout or "") + (result.stderr or "")).strip().replace(pairing_code, "[redacted]")
    if result.returncode != 0 or "successfully paired" not in output.lower():
        raise AdbError(output or f"adb pair failed for {serial}")
    return output


def connect_device(
    adb_bin: str,
    *,
    local_port: int,
    bind_address: str = "127.0.0.1",
    runner: Runner | None = None,
) -> str:
    serial = localhost_serial(local_port, bind_address=bind_address)
    result = _run([adb_bin, "connect", serial], runner=runner, timeout=15.0)
    output = ((result.stdout or "") + (result.stderr or "")).strip()
    lowered = output.lower()
    if result.returncode != 0 or (
        "connected to" not in lowered and "already connected" not in lowered
    ):
        raise AdbError(output or f"adb connect failed for {serial}")
    return output


def disconnect_device(
    adb_bin: str,
    *,
    local_port: int,
    bind_address: str = "127.0.0.1",
    runner: Runner | None = None,
) -> str:
    serial = localhost_serial(local_port, bind_address=bind_address)
    result = _run([adb_bin, "disconnect", serial], runner=runner, timeout=15.0)
    output = ((result.stdout or "") + (result.stderr or "")).strip()
    if result.returncode != 0:
        raise AdbError(output or f"adb disconnect failed for {serial}")
    return output or f"disconnected {serial}"


def measure_shell_latency_ms(
    adb_bin: str,
    *,
    serial: str,
    runner: Runner | None = None,
    clock: Callable[[], float] | None = None,
) -> float:
    timer = clock or time.perf_counter
    started = timer()
    result = _run(
        [adb_bin, "-s", serial, "shell", "echo", "termux-cf-adb"],
        runner=runner,
        timeout=10.0,
    )
    elapsed_ms = (timer() - started) * 1000.0
    if result.returncode != 0:
        detail = ((result.stderr or "") + (result.stdout or "")).strip()
        raise AdbError(detail or f"adb shell failed for {serial}")
    return elapsed_ms


def benchmark_device(
    adb_bin: str,
    *,
    serial: str,
    count: int = 5,
    runner: Runner | None = None,
    clock: Callable[[], float] | None = None,
) -> LatencyStats:
    if count < 1 or count > 50:
        raise AdbError("benchmark count must be between 1 and 50")
    samples = [
        measure_shell_latency_ms(
            adb_bin, serial=serial, runner=runner, clock=clock
        )
        for _ in range(count)
    ]
    return summarize_latencies(samples)
