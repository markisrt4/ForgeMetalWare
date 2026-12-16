"""Transport safety and error redaction."""

import subprocess

import pytest

from forge_core.ssh import is_ssh, preflight, classify


@pytest.mark.parametrize(
    "url",
    [
        "git@host:project",
        "ssh://host/project",
        "[::1]:project",
        "git+ssh://host/project",
    ],
)
def test_transports(url):
    assert is_ssh(url)


@pytest.mark.parametrize(
    "url", ["https://host/repo", "./repo:path", "file:///path", "/path", "C:/repo"]
)
def test_non_ssh(url):
    assert not is_ssh(url)


def test_redaction():
    assert (
        classify(b"secret@host: Permission denied (publickey)")
        == "authentication rejected"
    )


def test_push_destination(monkeypatch, tmp_path):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if "config" in command:
            return subprocess.CompletedProcess(command, 1, b"", b"")
        if "ls-remote" in command:
            assert "StrictHostKeyChecking=yes" in kwargs["env"]["GIT_SSH_COMMAND"]
            assert kwargs["stdin"] == subprocess.DEVNULL
            return subprocess.CompletedProcess(command, 0, b"", b"")
        return subprocess.CompletedProcess(
            command,
            0,
            b"git@host:repo" if "--push" in command else b"https://host/repo",
            b"",
        )

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr("shutil.which", lambda name: name)
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    monkeypatch.delenv("GIT_SSH", raising=False)
    assert preflight(tmp_path, "origin") == 1
    assert calls[-1][1] == "ls-remote"
