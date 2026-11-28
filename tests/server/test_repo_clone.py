"""Cloning: only safe addresses, never over an existing folder, no shell."""

from __future__ import annotations

import subprocess

import pytest

from openjarvis.server import repo_clone as rc

from .test_workspace_routes import _client, home  # noqa: F401  (fixtures)


class Fake:
    """Stands in for subprocess.run: records the command, makes the clone."""

    def __init__(self, ok: bool = True, err: str = ""):
        self.ok, self.err, self.calls = ok, err, []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if self.ok:
            target = cmd[-3] if cmd[1:3] == ["repo", "clone"] else cmd[-1]
            if cmd[1:3] == ["repo", "clone"]:
                target = cmd[4]
            (__import__("pathlib").Path(target) / ".git").mkdir(parents=True)
        return subprocess.CompletedProcess(cmd, 0 if self.ok else 128, "", self.err)


@pytest.fixture()
def no_gh(monkeypatch):
    monkeypatch.setattr(rc.shutil, "which", lambda *a, **k: None)


class TestAddress:
    @pytest.mark.parametrize(
        "raw,url,slug",
        [
            ("owner/name", "https://github.com/owner/name", "owner/name"),
            ("owner/name.git", "https://github.com/owner/name", "owner/name"),
            ("git@github.com:o/r.git", "https://github.com/o/r", "o/r"),
            ("https://github.com/o/r.git", "https://github.com/o/r.git", "o/r"),
            ("https://gitlab.com/g/p", "https://gitlab.com/g/p", None),
        ],
    )
    def test_accepted(self, raw, url, slug):
        assert rc.parse_address(raw) == (url, slug)

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "--upload-pack=evil",
            "-o/x",
            "file:///etc",
            "/home/me/repo",
            "../x",
            "ext::sh -c id",
            "ssh://host/x",
            "http://github.com/o/r",
            "https://user:pw@github.com/o/r",
            "https://github.com/o r",
            "a/b/c",
        ],
    )
    def test_refused(self, raw):
        with pytest.raises(ValueError):
            rc.parse_address(raw)


class TestClone:
    def test_clones_into_parent_without_a_shell(self, tmp_path, monkeypatch, no_gh):
        fake = Fake()
        monkeypatch.setattr(rc.subprocess, "run", fake)
        target = rc.clone_repo("https://gitlab.com/g/proj.git", tmp_path)
        assert target == tmp_path / "proj" and (target / ".git").exists()
        cmd, kw = fake.calls[0]
        assert cmd[:3] == ["git", "clone", "--quiet"] and "--" in cmd
        assert "shell" not in kw and kw["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert kw["env"]["GIT_ALLOW_PROTOCOL"] == "https"

    def test_uses_gh_for_github(self, tmp_path, monkeypatch):
        fake = Fake()
        monkeypatch.setattr(rc.shutil, "which", lambda *a, **k: "/usr/bin/gh")
        monkeypatch.setattr(rc.subprocess, "run", fake)
        rc.clone_repo("owner/name", tmp_path)
        cmd = fake.calls[0][0]
        assert cmd[:4] == ["/usr/bin/gh", "repo", "clone", "owner/name"]

    def test_never_touches_an_existing_target(self, tmp_path, monkeypatch, no_gh):
        monkeypatch.setattr(rc.subprocess, "run", Fake())
        (tmp_path / "proj").mkdir()
        with pytest.raises(ValueError, match="already exists"):
            rc.clone_repo("https://gitlab.com/g/proj", tmp_path)

    @pytest.mark.parametrize("name", ["", "../x", "a/b", ".hidden", "-x", "a b"])
    def test_folder_name_is_checked(self, tmp_path, monkeypatch, no_gh, name):
        fake = Fake()
        monkeypatch.setattr(rc.subprocess, "run", fake)
        if name == "":
            rc.clone_repo("https://gitlab.com/g/proj", tmp_path, name)  # derived
        else:
            with pytest.raises(ValueError):
                rc.clone_repo("https://gitlab.com/g/proj", tmp_path, name)
            assert fake.calls == []

    def test_failure_reports_the_reason(self, tmp_path, monkeypatch, no_gh):
        monkeypatch.setattr(
            rc.subprocess, "run", Fake(ok=False, err="fatal: repository not found")
        )
        with pytest.raises(ValueError, match="not found"):
            rc.clone_repo("https://gitlab.com/g/nope", tmp_path)

    def test_timeout(self, tmp_path, monkeypatch, no_gh):
        def boom(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, 1)

        monkeypatch.setattr(rc.subprocess, "run", boom)
        with pytest.raises(ValueError, match="too long"):
            rc.clone_repo("https://gitlab.com/g/p", tmp_path)


class TestEndpoint:
    def test_needs_the_gates(self, home):  # noqa: F811
        client, headers = _client()
        body = {"url": "o/r", "parent": str(home)}
        assert client.post("/v1/workspace/clone", json=body).status_code == 403
        bad = {**headers, "origin": "http://evil.example"}
        assert (
            client.post("/v1/workspace/clone", headers=bad, json=body).status_code
            == 403
        )

    def test_clone_returns_the_repo(self, home, monkeypatch, no_gh):  # noqa: F811
        monkeypatch.setattr(rc.subprocess, "run", Fake())
        client, headers = _client()
        res = client.post(
            "/v1/workspace/clone",
            headers=headers,
            json={"url": "https://gitlab.com/g/proj", "parent": str(home)},
        )
        assert res.status_code == 200, res.text
        assert res.json()["name"] == "proj"

    def test_destination_must_be_inside_home(self, home, monkeypatch, no_gh):  # noqa: F811
        fake = Fake()
        monkeypatch.setattr(rc.subprocess, "run", fake)
        client, headers = _client()
        res = client.post(
            "/v1/workspace/clone",
            headers=headers,
            json={"url": "o/r", "parent": "/tmp"},
        )
        assert res.status_code == 403 and fake.calls == []

    def test_bad_address_is_a_400(self, home):  # noqa: F811
        client, headers = _client()
        res = client.post(
            "/v1/workspace/clone",
            headers=headers,
            json={"url": "--upload-pack=x", "parent": str(home)},
        )
        assert res.status_code == 400
