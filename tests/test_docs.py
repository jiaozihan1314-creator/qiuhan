"""Documentation checks for install, pairing, and device_ip guidance."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC_FILES = [
    ROOT / "README.md",
    ROOT / "CONTRIBUTING.md",
    ROOT / "SECURITY.md",
]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_readme_documents_pypi_and_source_install() -> None:
    text = _read(ROOT / "README.md")
    assert "https://pypi.org/project/termux-cf-adb/" in text
    quick_start = text.split("## Quick Start", 1)[1].split("## Architecture", 1)[0]
    assert "python3 -m pip install termux-cf-adb" in quick_start
    assert "pipx install termux-cf-adb" in quick_start
    assert quick_start.index("python3 -m pip install termux-cf-adb") < quick_start.index(
        "[source installation instructions](#installation)"
    )


def test_readme_installation_documents_source_fallback() -> None:
    text = _read(ROOT / "README.md")
    installation = text.split("## Installation", 1)[1].split("## Usage", 1)[0]
    assert "if a release is not yet available on PyPI" in installation
    assert "pip install git+https://github.com/jiaozihan1314-creator/qiuhan.git" in installation
    assert "git clone https://github.com/jiaozihan1314-creator/qiuhan.git" in installation
    assert "pip install -e ." in installation


def test_readme_documents_disconnect_pairing_prompt_and_device_ip() -> None:
    text = _read(ROOT / "README.md")
    assert "termux-cf-adb disconnect" in text
    assert "termux-cf-adb stop" in text
    assert "termux-cf-adb pair --pairing-port 37001" in text
    assert "getpass" in text
    assert "shell history" in text
    assert "Wireless debugging" in text
    assert "192.168.1.100" in text
    assert "127.0.0.1" in text
