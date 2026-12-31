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


def test_docs_do_not_present_pypi_install_as_available() -> None:
    forbidden = (
        "pip install termux-cf-adb",
        "pip3 install termux-cf-adb",
        "python -m pip install termux-cf-adb",
        "python3 -m pip install termux-cf-adb",
    )
    for path in DOC_FILES:
        text = _read(path)
        for snippet in forbidden:
            for line in text.splitlines():
                stripped = line.strip().strip("`")
                if snippet in stripped and "not" not in stripped.lower() and "until" not in stripped.lower():
                    raise AssertionError(
                        f"{path.name} still tells users to run {snippet!r}: {line}"
                    )


def test_readme_quick_start_uses_repository_install() -> None:
    text = _read(ROOT / "README.md")
    assert "pip install git+https://github.com/jiaozihan1314-creator/qiuhan.git" in text
    assert "git clone https://github.com/jiaozihan1314-creator/qiuhan.git" in text
    assert "pip install -e ." in text
    lowered = text.lower()
    assert "not published on pypi" in lowered or "not on pypi" in lowered
    assert "planned" in lowered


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
