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
    assert "When a release is available on PyPI" in text
    assert "pip install termux-cf-adb" in text


def test_readme_quick_start_uses_repository_install() -> None:
    text = _read(ROOT / "README.md")
    assert "pip install git+https://github.com/jiaozihan1314-creator/qiuhan.git" in text
    assert "git clone https://github.com/jiaozihan1314-creator/qiuhan.git" in text
    assert "pip install -e ." in text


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
