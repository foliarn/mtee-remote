"""The update from a local archive (`--update-from`), and the message for a private source."""

from __future__ import annotations

import io
import tarfile
import urllib.error
from pathlib import Path
from typing import Any, ClassVar

import pytest

from mtee_remote_admin import cli
from mtee_remote_admin.paths import Origin
from mtee_remote_admin.updater import (
    PRIVATE_SOURCE_MESSAGE,
    PrivateSourceError,
    UpdateError,
    download,
)

SERVER = {"server/compose.yaml": "services: {}\n", "server/admin/pyproject.toml": "[project]\n"}


def make_archive(path: Path, files: dict[str, str]) -> Path:
    with tarfile.open(path, "w:gz") as bundle:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"mtee-remote/{name}")
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
    return path


class FakeCompose:
    calls: ClassVar[list[str]] = []

    def __init__(self, where: Any, run: Any = None) -> None:
        self.where = where

    def build(self) -> str:
        FakeCompose.calls.append("build")
        return ""

    def up(self) -> str:
        FakeCompose.calls.append("up")
        return ""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "home"
    config = tmp_path / "config"
    config.mkdir()
    (config / "server.env").write_text("PORT=8099\nBIND_ADDRESS=127.0.0.1\n", encoding="utf-8")
    monkeypatch.setenv("MTEE_REMOTE_HOME", str(root))
    monkeypatch.setenv("MTEE_REMOTE_CONFIG", str(config))
    FakeCompose.calls = []
    monkeypatch.setattr(cli, "Compose", FakeCompose)
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)
    return root


def http_error(code: int) -> Any:
    def opener(url: str, timeout: float) -> Any:
        raise urllib.error.HTTPError(url, code, "refused", {}, None)

    return opener


def test_a_private_or_missing_repository_gets_the_pc_message(tmp_path: Path) -> None:
    for code in (401, 403, 404):
        with pytest.raises(PrivateSourceError) as caught:
            download(Origin("someone/private", "main"), tmp_path / "x.tgz", http_error(code))
        assert str(caught.value) == PRIVATE_SOURCE_MESSAGE
        assert isinstance(caught.value, UpdateError)


def test_another_http_error_keeps_the_download_message(tmp_path: Path) -> None:
    with pytest.raises(UpdateError, match="HTTP 500") as caught:
        download(Origin("someone/mtee-remote", "main"), tmp_path / "x.tgz", http_error(500))
    assert not isinstance(caught.value, PrivateSourceError)


def test_update_from_replaces_the_source_rebuilds_and_waits_for_health(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = make_archive(tmp_path / "mtee-remote-abc.tar.gz", {**SERVER, "VERSION": "2"})
    (home / "source").mkdir(parents=True)
    (home / "source" / "VERSION").write_text("1", encoding="utf-8")
    answers = iter([(False, ""), (True, "0.3.0")])
    monkeypatch.setattr(cli, "health", lambda host, port: next(answers))

    assert cli.main(["--update-from", str(archive)]) == 0

    assert (home / "source" / "VERSION").read_text(encoding="utf-8") == "2"
    assert (home / "source.previous" / "VERSION").read_text(encoding="utf-8") == "1"
    assert FakeCompose.calls == ["build", "up"]
    assert capsys.readouterr().out == (
        "Updated from mtee-remote-abc.tar.gz: answers (version 0.3.0) on port 8099.\n"
    )


def test_update_from_fails_when_health_never_answers(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = make_archive(tmp_path / "one.tar.gz", SERVER)
    monkeypatch.setattr(cli, "health", lambda host, port: (False, ""))
    monkeypatch.setattr(cli, "HEALTH_WAIT_S", 4)

    assert cli.update_from(archive) == 1

    assert "does not answer on 127.0.0.1:8099 after 4 s" in capsys.readouterr().err


def test_update_from_refuses_a_missing_archive_and_an_unset_server(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.update_from(tmp_path / "missing.tar.gz") == 1
    assert "No archive" in capsys.readouterr().err

    (tmp_path / "config" / "server.env").unlink()
    archive = make_archive(tmp_path / "one.tar.gz", SERVER)
    assert cli.update_from(archive) == 1
    assert "Not set up" in capsys.readouterr().err
    assert FakeCompose.calls == []


def test_update_from_reports_an_archive_without_a_server(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = make_archive(tmp_path / "bad.tar.gz", {"README.md": "hi"})

    assert cli.update_from(archive) == 1

    assert "no MTEE Remote server" in capsys.readouterr().err
    assert FakeCompose.calls == [], "nothing is rebuilt when the archive is refused"
