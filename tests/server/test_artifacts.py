"""Artifacts: the local store, the MCP tools of a window and the app routes."""

from __future__ import annotations

import json
import multiprocessing
import subprocess
import sys
from pathlib import Path

import pytest

from openjarvis.server import artifacts, artifacts_mcp, claude_routes


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


# ---- the store ---------------------------------------------------------------


def test_create_keeps_the_page_and_its_meta_on_disk():
    made = artifacts.create(
        "Recette CRM", "html", "<h1>ok</h1>", repo="/home/u/r", window="w1"
    )
    assert made["id"].startswith("a-") and made["version"] == 1
    assert made["repo"] == "/home/u/r" and made["window"] == "w1"
    folder = artifacts.root() / made["id"]
    assert (folder / "v1.html").read_text() == "<h1>ok</h1>"
    assert json.loads((folder / "meta.json").read_text())["title"] == "Recette CRM"


def test_update_keeps_each_version_and_can_read_an_old_one():
    a = artifacts.create("T", "markdown", "# one")
    b = artifacts.update(a["id"], "# two", title="T2")
    assert b["version"] == 2 and b["title"] == "T2" and b["versions"] == [1, 2]
    assert artifacts.read(a["id"])["content"] == "# two"
    old = artifacts.read(a["id"], 1)
    assert old["content"] == "# one" and old["shown_version"] == 1


def test_only_the_newest_versions_are_kept():
    a = artifacts.create("T", "csv", "a,b")
    for n in range(artifacts.MAX_VERSIONS + 5):
        last = artifacts.update(a["id"], f"a,b\n{n},1")
    assert len(last["versions"]) == artifacts.MAX_VERSIONS
    assert last["versions"][-1] == last["version"]
    assert not (artifacts.root() / a["id"] / "v1.csv").exists()
    with pytest.raises(artifacts.ArtifactError):
        artifacts.read(a["id"], 1)


def test_list_is_newest_first():
    first = artifacts.create("first", "csv", "x")
    second = artifacts.create("second", "csv", "y")
    artifacts.update(first["id"], "z")
    assert [m["title"] for m in artifacts.list_all()] == ["first", "second"]
    assert second["id"] in {m["id"] for m in artifacts.list_all()}


@pytest.mark.parametrize(
    "args",
    [
        ("", "html", "x"),  # no title
        ("t", "exe", "x"),  # unknown type
        ("t", "html", ""),  # empty
        ("t", "html", "   "),
        ("t", "html", "a\x00b"),  # NUL
        ("t", "json", "{not json"),
    ],
)
def test_bad_requests_are_refused_with_a_reason(args):
    with pytest.raises(artifacts.ArtifactError):
        artifacts.create(*args)
    assert artifacts.list_all() == []


def test_size_and_count_limits(monkeypatch):
    with pytest.raises(artifacts.ArtifactError, match="too large"):
        artifacts.create("t", "html", "x" * (artifacts.MAX_BYTES + 1))
    monkeypatch.setattr(artifacts, "MAX_ARTIFACTS", 2)
    artifacts.create("a", "csv", "1")
    artifacts.create("b", "csv", "1")
    with pytest.raises(artifacts.ArtifactError, match="Too many"):
        artifacts.create("c", "csv", "1")


@pytest.mark.parametrize(
    "bad_id", ["", "../x", "a-../..", "a-123", "A-" + "0" * 12, "a-" + "g" * 12, "x/y"]
)
def test_ids_cannot_leave_the_store(bad_id):
    with pytest.raises(artifacts.ArtifactError):
        artifacts.read(bad_id)
    with pytest.raises(artifacts.ArtifactError):
        artifacts.update(bad_id, "x")


def test_title_is_cleaned_and_clipped():
    made = artifacts.create("a\nb\x07c" + "z" * 300, "csv", "x")
    assert "\n" not in made["title"] and "\x07" not in made["title"]
    assert len(made["title"]) == artifacts.MAX_TITLE


# ---- several writers at once ------------------------------------------------------


def _update_worker(barrier, results, artifact_id, n):
    barrier.wait()
    try:
        artifacts.update(artifact_id, f"a,b\n{n},1")
        results.put("ok")
    except Exception as exc:  # noqa: BLE001 - the test reports whatever happened
        results.put(repr(exc))


def _create_worker(barrier, results, n):
    barrier.wait()
    try:
        artifacts.create(f"t{n}", "csv", "a")
        results.put("ok")
    except artifacts.ArtifactError as exc:
        results.put("refused" if "Too many" in str(exc) else repr(exc))
    except Exception as exc:  # noqa: BLE001
        results.put(repr(exc))


def _run_together(target, count, *extra):
    """Start `count` processes at the same instant; return what each one said."""
    ctx = multiprocessing.get_context("fork")
    barrier, results = ctx.Barrier(count), ctx.Queue()
    procs = [
        ctx.Process(target=target, args=(barrier, results, *extra, n))
        for n in range(count)
    ]
    for proc in procs:
        proc.start()
    said = [results.get(timeout=60) for _ in procs]
    for proc in procs:
        proc.join(timeout=30)
    return said


def _update_target(barrier, results, artifact_id, n):
    _update_worker(barrier, results, artifact_id, n)


def test_simultaneous_updates_lose_no_version():
    a = artifacts.create("T", "csv", "a,b")
    workers = 4
    assert _run_together(_update_target, workers, a["id"]) == ["ok"] * workers
    meta = artifacts.read(a["id"])
    assert meta["version"] == workers + 1
    assert meta["versions"] == list(range(1, workers + 2))
    contents = {artifacts.read(a["id"], v)["content"] for v in meta["versions"]}
    assert len(contents) == workers + 1  # nothing overwrote anything


def test_simultaneous_creations_respect_the_cap(monkeypatch):
    monkeypatch.setattr(artifacts, "MAX_ARTIFACTS", 5)
    for n in range(3):
        artifacts.create(f"seed{n}", "csv", "a")  # 2 places left
    said = _run_together(_create_worker, 8)
    assert sorted(said) == ["ok", "ok"] + ["refused"] * 6
    assert len(artifacts.list_all()) == 5


def test_a_trailing_newline_is_not_a_valid_id():
    made = artifacts.create("T", "csv", "x")
    with pytest.raises(artifacts.ArtifactError):
        artifacts.read(made["id"] + "\n")


# ---- the MCP tools -------------------------------------------------------------


def call(name, **arguments):
    reply = artifacts_mcp.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    result = reply["result"]
    text = result["content"][0]["text"]
    return result["isError"], (json.loads(text) if not result["isError"] else text)


def test_the_window_creates_updates_lists_and_reads(monkeypatch):
    monkeypatch.setenv("ARTIFACTS_REPO", "/home/u/repo")
    monkeypatch.setenv("ARTIFACTS_WINDOW", "win-9")
    err, made = call("artifact_create", title="Plan", type="markdown", content="# a")
    assert not err and made["repo"] == "/home/u/repo" and made["window"] == "win-9"
    err, up = call("artifact_update", id=made["id"], content="# b")
    assert not err and up["version"] == 2
    err, listed = call("artifact_list")
    assert not err and [m["id"] for m in listed] == [made["id"]]
    err, got = call("artifact_read", id=made["id"], version=1)
    assert not err and got["content"] == "# a"


def test_a_refusal_comes_back_as_a_tool_error_with_its_reason():
    err, text = call("artifact_create", title="t", type="json", content="{nope")
    assert err and "not valid JSON" in text
    err, text = call("artifact_read", id="a-000000000000")
    assert err and "Unknown artifact" in text


def test_protocol_basics():
    init = artifacts_mcp.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    )
    assert init["result"]["serverInfo"]["name"] == "artifacts"
    tools = artifacts_mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in tools["result"]["tools"]}
    assert names == {
        "artifact_create",
        "artifact_import",
        "artifact_update",
        "artifact_list",
        "artifact_read",
        "artifact_publish_prepare",
    }
    assert artifacts_mcp.handle({"jsonrpc": "2.0", "method": "notifications/x"}) is None
    unknown = artifacts_mcp.handle(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "rm"}}
    )
    assert unknown["error"]["code"] == -32602


def test_the_program_runs_as_a_subprocess(home):
    msg = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "artifact_create",
                "arguments": {"title": "sub", "type": "csv", "content": "a,b"},
            },
        }
    )
    out = subprocess.run(
        [sys.executable, "-m", "openjarvis.server.artifacts_mcp"],
        input=msg + "\n",
        capture_output=True,
        text=True,
        timeout=30,
        env={
            **__import__("os").environ,
            "OPENJARVIS_HOME": str(home / "oj"),
            "ARTIFACTS_REPO": "/r",
            "ARTIFACTS_WINDOW": "w",
        },
    )
    reply = json.loads(out.stdout.splitlines()[0])
    assert reply["result"]["isError"] is False
    assert [m["title"] for m in artifacts.list_all()] == ["sub"]


# ---- a window gets the tools ----------------------------------------------------


def test_every_code_window_carries_the_artifact_server(home):
    session = claude_routes.Session(
        sid="s",
        cwd=str(home),
        permission_mode="default",
        model=None,
        resume=None,
        kind="code",
        api_base="http://127.0.0.1:1",
    )
    try:
        cmd = session.command("claude")
        cfg = json.loads(open(cmd[cmd.index("--mcp-config") + 1]).read())
        entry = cfg["mcpServers"]["artifacts"]
        assert entry["args"] == ["-m", "openjarvis.server.artifacts_mcp"]
        assert entry["env"]["ARTIFACTS_REPO"] == str(home)
        assert entry["env"]["ARTIFACTS_WINDOW"] == "s"
        assert entry["env"]["OPENJARVIS_HOME"] == str(home / "oj")
    finally:
        session.forget_config()


def test_the_jarvis_chat_does_not_get_the_artifact_tools(home):
    session = claude_routes.Session(
        sid="j",
        cwd=str(home),
        permission_mode="auto",
        model=None,
        resume=None,
        kind="jarvis",
        api_base="http://127.0.0.1:1",
    )
    try:
        cmd = session.command("claude")
        cfg = json.loads(open(cmd[cmd.index("--mcp-config") + 1]).read())
        assert "artifacts" not in cfg["mcpServers"]
    finally:
        session.forget_config()


# ---- the routes ------------------------------------------------------------------


def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openjarvis.server import artifacts_routes
    from openjarvis.server import terminal_routes as tr
    from openjarvis.server import workspace_routes as wr

    app = FastAPI()
    app.include_router(artifacts_routes.create_artifacts_router())
    app.state.allowed_origins = ["http://localhost:5173"]
    app.state.bind_host = "127.0.0.1"
    client = TestClient(app, base_url="http://localhost:8010")
    headers = {
        "origin": "http://localhost:5173",
        "host": "localhost:8010",
        wr.TOKEN_HEADER: tr.get_terminal_token(app),
    }
    return client, headers


def test_routes_create_list_read_update():
    c, h = _client()
    made = c.post(
        "/v1/artifacts",
        json={"title": "Page", "type": "html", "content": "<p>x</p>", "repo": "/r"},
        headers=h,
    ).json()
    assert made["version"] == 1
    assert [m["id"] for m in c.get("/v1/artifacts", headers=h).json()["artifacts"]] == [
        made["id"]
    ]
    got = c.get(f"/v1/artifacts/{made['id']}", headers=h).json()
    assert got["content"] == "<p>x</p>"
    up = c.put(f"/v1/artifacts/{made['id']}", json={"content": "<p>y</p>"}, headers=h)
    assert up.json()["version"] == 2
    old = c.get(f"/v1/artifacts/{made['id']}?version=1", headers=h).json()
    assert old["content"] == "<p>x</p>"


def test_routes_drive_scope_setting():
    c, h = _client()
    first = c.get("/v1/artifact-drive/settings", headers=h).json()
    assert first["scope"] == "private" and first["folder"] is False
    put = c.put(
        "/v1/artifact-drive/settings", json={"scope": "anyone_with_link"}, headers=h
    )
    assert put.json() == {"scope": "anyone_with_link"}
    assert c.get("/v1/artifact-drive/settings", headers=h).json()["scope"] == (
        "anyone_with_link"
    )
    bad = c.put("/v1/artifact-drive/settings", json={"scope": "world"}, headers=h)
    assert bad.status_code == 400
    c2, _ = _client()
    assert c2.get("/v1/artifact-drive/settings").status_code == 403
    assert (
        c2.put("/v1/artifact-drive/settings", json={"scope": "private"}).status_code
        == 403
    )


def test_routes_forget_the_drive_folder():
    from openjarvis.server import artifact_drive

    artifact_drive._write_settings({"folder_id": "AFolderIdAFolderId"})
    c, h = _client()
    assert c.get("/v1/artifact-drive/settings", headers=h).json()["folder"] is True
    assert c.delete("/v1/artifact-drive/folder", headers=h).json() == {"folder": False}
    assert c.get("/v1/artifact-drive/settings", headers=h).json()["folder"] is False
    c2, _ = _client()
    assert c2.delete("/v1/artifact-drive/folder").status_code == 403


def test_routes_report_refusals_and_missing_things():
    c, h = _client()
    bad = c.post(
        "/v1/artifacts", json={"title": "t", "type": "exe", "content": "x"}, headers=h
    )
    assert bad.status_code == 400
    assert c.get("/v1/artifacts/a-000000000000", headers=h).status_code == 404
    assert c.get("/v1/artifacts/..%2F..%2Fetc", headers=h).status_code in (404, 400)


def test_routes_need_the_gates():
    c, _ = _client()
    assert c.get("/v1/artifacts").status_code == 403
    assert (
        c.post(
            "/v1/artifacts", json={"title": "t", "type": "csv", "content": "x"}
        ).status_code
        == 403
    )


def test_only_the_six_tools_skip_the_approval_card():
    allowed = {artifacts_mcp.PREFIX + name for name in artifacts_mcp.TOOLS}
    assert allowed == {
        "mcp__artifacts__artifact_create",
        "mcp__artifacts__artifact_import",
        "mcp__artifacts__artifact_update",
        "mcp__artifacts__artifact_list",
        "mcp__artifacts__artifact_read",
        "mcp__artifacts__artifact_publish_prepare",
    }


# ---- folders, move and trash ---------------------------------------------------------


def test_folders_can_be_made_renamed_and_removed_without_losing_an_artifact():
    a = artifacts.create("One", "markdown", "# 1")
    b = artifacts.create("Two", "markdown", "# 2")
    work = artifacts.create_folder("  Work  ")
    assert work["name"] == "Work" and work["id"].startswith("f-")
    assert artifacts.read(a["id"])["folder"] is None
    assert artifacts.set_folder(a["id"], work["id"])["folder"] == work["id"]
    artifacts.set_folder(b["id"], work["id"])
    # a folder is a label: the content and the version are untouched
    assert artifacts.read(a["id"])["content"] == "# 1"
    artifacts.update(a["id"], "# 1b")
    assert artifacts.read(a["id"])["folder"] == work["id"]  # an update keeps it
    assert artifacts.rename_folder(work["id"], "Clients")["name"] == "Clients"
    assert artifacts.delete_folder(work["id"]) == 2
    assert artifacts.list_folders() == []
    assert artifacts.read(a["id"])["folder"] is None
    assert artifacts.read(a["id"])["content"] == "# 1b"


def test_folder_rules():
    first = artifacts.create_folder("Same")
    with pytest.raises(artifacts.ArtifactError):
        artifacts.create_folder("same")  # no two folders with one name
    with pytest.raises(artifacts.ArtifactError):
        artifacts.create_folder("   ")
    other = artifacts.create_folder("Other")
    with pytest.raises(artifacts.ArtifactError):
        artifacts.rename_folder(other["id"], "SAME")
    art = artifacts.create("A", "markdown", "x")
    with pytest.raises(artifacts.ArtifactError):
        artifacts.set_folder(art["id"], "f-00000000")  # unknown folder
    with pytest.raises(artifacts.ArtifactError):
        artifacts.delete_folder("f-00000000")
    assert artifacts.create_folder("x" * 200)["name"] == "x" * artifacts.MAX_FOLDER_NAME
    assert first["id"] != other["id"]


def test_too_many_folders(monkeypatch):
    monkeypatch.setattr(artifacts, "MAX_FOLDERS", 2)
    artifacts.create_folder("a")
    artifacts.create_folder("b")
    with pytest.raises(artifacts.ArtifactError):
        artifacts.create_folder("c")


def test_a_broken_folder_file_means_no_folder_and_an_unknown_one_is_ignored():
    art = artifacts.create("A", "markdown", "x")
    (artifacts.root() / ".folders.json").write_text("not json")
    assert artifacts.list_folders() == []
    meta = artifacts.root() / art["id"] / "meta.json"
    data = json.loads(meta.read_text())
    data["folder"] = "../../etc"
    meta.write_text(json.dumps(data))
    assert artifacts.read(art["id"])["folder"] is None


def test_the_trash_keeps_the_artifact_and_is_never_a_removal(tmp_path):
    art = artifacts.create("Page", "markdown", "# keep")
    moved = artifacts.trash(art["id"])
    assert (Path(moved) / "meta.json").is_file()
    assert (Path(moved) / "v1.md").read_text() == "# keep"
    assert moved.startswith(str(Path.home() / ".jarvis-trash"))
    assert all(m["id"] != art["id"] for m in artifacts.list_all())
    with pytest.raises(artifacts.ArtifactError):
        artifacts.read(art["id"])
    with pytest.raises(artifacts.ArtifactError):
        artifacts.trash(art["id"])  # already gone


def test_two_trashed_artifacts_never_collide(monkeypatch):
    # same second, two artifacts, and even the same id trashed twice by hand
    monkeypatch.setattr(artifacts.time, "strftime", lambda *a: "20260101-000000")
    one = artifacts.create("A", "markdown", "1")
    two = artifacts.create("B", "markdown", "2")
    first = artifacts.trash(one["id"])
    second = artifacts.trash(two["id"])
    assert first != second and Path(first).is_dir() and Path(second).is_dir()
    again = artifacts.create("A", "markdown", "1")
    (artifacts.root() / again["id"]).rename(artifacts.root() / one["id"])
    third = artifacts.trash(one["id"])
    assert third not in (first, second) and Path(first).is_dir()


def test_folder_names_are_normalised():
    composed = artifacts.create_folder("Projets \u00e9t\u00e9")
    with pytest.raises(artifacts.ArtifactError):
        artifacts.create_folder("Projets e\u0301te\u0301")  # same name, decomposed
    assert composed["name"] == "Projets \u00e9t\u00e9"


def test_routes_folders_move_and_delete_with_a_confirmation():
    c, h = _client()
    art = c.post(
        "/v1/artifacts",
        json={"title": "T", "type": "markdown", "content": "# t"},
        headers=h,
    ).json()
    folder = c.post("/v1/artifact-folders", json={"name": "Reports"}, headers=h).json()
    assert c.get("/v1/artifact-folders", headers=h).json()["folders"][0]["name"] == (
        "Reports"
    )
    moved = c.put(
        f"/v1/artifacts/{art['id']}/folder", json={"folder": folder["id"]}, headers=h
    )
    assert moved.json()["folder"] == folder["id"]
    listed = c.get("/v1/artifacts", headers=h).json()["artifacts"]
    assert listed[0]["folder"] == folder["id"]
    back = c.put(f"/v1/artifacts/{art['id']}/folder", json={"folder": None}, headers=h)
    assert back.json()["folder"] is None
    bad = c.put(
        f"/v1/artifacts/{art['id']}/folder", json={"folder": "f-ffffffff"}, headers=h
    )
    assert bad.status_code == 400
    assert (
        c.put(
            f"/v1/artifact-folders/{folder['id']}", json={"name": "Done"}, headers=h
        ).json()["name"]
        == "Done"
    )
    # deleting needs the token from prepare-delete, once, for this artifact only
    denied = c.post(f"/v1/artifacts/{art['id']}/delete", json={"token": "x"}, headers=h)
    assert denied.status_code == 403
    prep = c.post(f"/v1/artifacts/{art['id']}/prepare-delete", headers=h).json()
    assert prep["summary"]["title"] == "T" and prep["summary"]["versions"] == 1
    other = artifacts.create("Other", "markdown", "x")
    wrong = c.post(
        f"/v1/artifacts/{other['id']}/delete", json={"token": prep["token"]}, headers=h
    )
    assert wrong.status_code == 403  # a token is for one artifact
    prep = c.post(f"/v1/artifacts/{art['id']}/prepare-delete", headers=h).json()
    done = c.post(
        f"/v1/artifacts/{art['id']}/delete", json={"token": prep["token"]}, headers=h
    )
    assert done.status_code == 200 and "artifact-" in done.json()["moved_to"]
    again = c.post(
        f"/v1/artifacts/{art['id']}/delete", json={"token": prep["token"]}, headers=h
    )
    assert again.status_code == 403  # single use
    assert c.get(f"/v1/artifacts/{art['id']}", headers=h).status_code == 404
    gone = c.delete(f"/v1/artifact-folders/{folder['id']}", headers=h)
    assert gone.json() == {"moved": 0}
    assert c.get("/v1/artifacts", headers=h).json()["artifacts"][0]["id"] == other["id"]


def test_the_new_routes_need_the_gates():
    c, _ = _client()
    for method, url, body in (
        ("get", "/v1/artifact-folders", None),
        ("post", "/v1/artifact-folders", {"name": "x"}),
        ("put", "/v1/artifact-folders/f-00000000", {"name": "x"}),
        ("delete", "/v1/artifact-folders/f-00000000", None),
        ("put", "/v1/artifacts/a-000000000000/folder", {"folder": None}),
        ("post", "/v1/artifacts/a-000000000000/prepare-delete", None),
        ("post", "/v1/artifacts/a-000000000000/delete", {"token": "x"}),
    ):
        res = getattr(c, method)(url, **({"json": body} if body is not None else {}))
        assert res.status_code == 403, url
