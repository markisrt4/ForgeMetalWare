"""Transport safety and error redaction."""

import subprocess

import pytest

from forge_core.ssh import classify, is_ssh, preflight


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
    assert classify(b"secret@host: Permission denied (publickey)") == "authentication rejected"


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


def test_encrypted_header_guidance(tmp_path):
    import base64

    from forge_core.ssh import agent_hint, default_keys, encrypted_header

    def header(cipher):
        prefix = b"openssh-key-v1\x00" + len(cipher).to_bytes(4, "big") + cipher
        return b"-----BEGIN " + b"OPENSSH PRIVATE KEY-----\n" + base64.b64encode(prefix)

    assert encrypted_header(header(b"aes256-ctr"))
    assert not encrypted_header(header(b"none"))
    assert not encrypted_header(b"malformed")
    assert "ssh-add" in agent_hint("empty", 1)
    assert not agent_hint("1 identities", 1)
    (tmp_path / "id_ed25519").write_bytes(header(b"aes256-ctr"))
    (tmp_path / "id_rsa").symlink_to(tmp_path / "id_ed25519")
    assert default_keys(tmp_path) == (1, 1)


def test_literal_alias_agent_comparison_and_dynamic_config(tmp_path):
    import hashlib
    from base64 import b64encode

    from forge_core.ssh_config import identity_status

    url = "git@private-host:repo"
    config = tmp_path / "config"
    config.write_text("Host private-*\n  HostName confidential\n  IdentityFile ~/.ssh/personal\n")
    (tmp_path / "personal.pub").write_bytes(b"ssh-ed25519 " + b64encode(b"example"))
    loaded = {b"SHA256:" + b64encode(hashlib.sha256(b"example").digest()).rstrip(b"=")}
    result = identity_status(tmp_path, url, loaded)
    assert "alias=True" in result and "missing=1" in result and "comparison=match" in result
    assert all(word not in result for word in ("private", "personal", "confidential", "SHA256"))
    assert "mismatch" in identity_status(tmp_path, url, set())
    config.write_text(f'Match exec "touch {tmp_path}/executed"\n')
    assert identity_status(tmp_path, url, loaded) == "indeterminate"
    assert not (tmp_path / "executed").exists()
