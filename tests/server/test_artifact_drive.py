"""Publishing an artifact on Drive: the frozen record, and the hook that enforces it."""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from openjarvis.server import artifact_drive as drive
from openjarvis.server import artifacts, artifacts_mcp, claude_routes, xlsx
from openjarvis.server import integration_settings as isettings

HOOK = Path(drive.__file__).parent / "hooks" / "drive_gate.py"
CREATE = drive.DRIVE_PREFIX + "create_file"
SHARE = drive.DRIVE_PREFIX + "share_file"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(isettings, "is_enabled", lambda key: True)
    drive.set_default_scope("private")
    drive._write_settings({**drive._settings(), "folder_id": FOLDER})  # already made
    return tmp_path


FOLDER = "1FolderIdFolderIdFolder"


def sheets_art(rows=None):
    content = json.dumps(
        {
            "sheets": [
                {
                    "name": "Recette",
                    "columns": ["N°", "Résultat"],
                    "rows": rows or [["1", "Réussi"], ["2", "=1+1"]],
                },
                {"name": "Synthèse", "columns": ["a", "b"], "rows": [["x", "y"]]},
            ]
        }
    )
    return artifacts.create("Recette CRM", "sheets", content)


def record(pid):
    return json.loads((drive.publish_dir() / f"{pid}.json").read_text("utf-8"))


# ---- prepare: check, convert, freeze ------------------------------------------------


def test_a_spreadsheet_becomes_an_xlsx_that_drive_turns_into_a_sheet_with_its_tabs():
    made = sheets_art()
    out = drive.prepare(made["id"])
    rec = record(out["publish"])
    assert rec["kind"] == "base64" and rec["what"] == "Google Sheet"
    assert rec["mime"].endswith("spreadsheetml.sheet") and rec["keep_format"] is False
    book = xlsx.read_workbook(
        base64.b64decode(rec["payload"]),
        max_sheets=5,
        max_rows=50,
        max_cols=10,
        max_cell=100,
    )
    assert [s["name"] for s in book] == ["Recette", "Synthèse"]
    assert rec["sha256"] == hashlib.sha256(base64.b64decode(rec["payload"])).hexdigest()
    assert rec["title"] == "Recette CRM (v1)"
    assert out["next"][0]["arguments"]["base64Content"] == f"publish:{out['publish']}"


def test_markdown_becomes_a_page_with_real_headings_and_tables_and_no_raw_html():
    md = "# Titre\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n<script>alert(1)</script>\n"
    made = artifacts.create("Notes", "markdown", md)
    out = drive.prepare(made["id"])
    rec = record(out["publish"])
    page = rec["payload"]
    assert rec["mime"] == "text/html" and rec["what"] == "Google Doc"
    assert "<h1>Titre</h1>" in page and "<table>" in page
    assert "<script>" not in page and "&lt;script&gt;" in page


def test_html_and_json_are_sent_the_way_drive_can_hold_them():
    page = artifacts.create("Page", "html", "<h1>x</h1>")
    rec = record(drive.prepare(page["id"])["publish"])
    assert rec["mime"] == "text/html" and rec["keep_format"] is False
    assert "style or scripts" in rec["what"]
    obj = artifacts.create("Objet", "json", '{"a": 1}')
    rec = record(drive.prepare(obj["id"])["publish"])
    assert rec["mime"] == "application/json" and rec["keep_format"] is True
    table = artifacts.create("Liste", "json", '[{"a": 1}, {"a": 2}]')
    assert record(drive.prepare(table["id"])["publish"])["what"] == "Google Sheet"


def test_the_record_is_private_and_a_new_version_is_a_new_publication():
    made = artifacts.create("Page", "markdown", "# v1")
    first = drive.prepare(made["id"])
    artifacts.update(made["id"], "# v2")
    second = drive.prepare(made["id"])
    assert first["publish"] != second["publish"]
    assert record(second["publish"])["version"] == 2
    assert record(second["publish"])["title"] == "Page (v2)"
    assert record(first["publish"])["title"] == "Page (v1)"
    path = drive.publish_dir() / f"{second['publish']}.json"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert oct(drive.publish_dir().stat().st_mode & 0o777) == "0o700"


@pytest.mark.parametrize(
    "secret",
    [
        "token ghp_" + "a1B2c3D4e5" * 4,
        "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----",
    ],
)
def test_a_secret_stops_the_publication_before_any_card(secret):
    for kind in ("markdown", "html", "json"):
        made = artifacts.create(
            f"x{kind}", kind, json.dumps({"k": secret}) if kind == "json" else secret
        )
        with pytest.raises(drive.PublishError, match="secret"):
            drive.prepare(made["id"])
    table = artifacts.create("T", "csv", "user,password\nalice,Hunter2Secret!\n")
    with pytest.raises(drive.PublishError, match="column"):
        drive.prepare(table["id"])
    assert (
        not list(drive.publish_dir().glob("*.json"))
        if drive.publish_dir().exists()
        else True
    )


def test_refusals_say_why(monkeypatch):
    made = artifacts.create("Page", "markdown", "# x")
    with pytest.raises(drive.PublishError, match="share must be"):
        drive.prepare(made["id"], share="everyone")
    with pytest.raises(drive.PublishError, match="Unknown artifact"):
        drive.prepare("a-000000000000")
    big = artifacts.create("Gros", "markdown", "x " * 300_000)
    with pytest.raises(drive.PublishError, match="Too big"):
        drive.prepare(big["id"])
    monkeypatch.setattr(isettings, "is_enabled", lambda key: False)
    with pytest.raises(drive.PublishError, match="turned off"):
        drive.prepare(made["id"])


def test_the_window_gets_the_calls_to_make_and_never_the_content():
    made = artifacts.create("Page", "markdown", "# secret-looking but fine")
    out = drive.prepare(made["id"], share="anyone_with_link")
    assert [s["tool"] for s in out["next"]] == [CREATE, SHARE]
    assert out["next"][1]["arguments"]["permissionId"] == "anyoneWithLink"
    assert out["who_can_open"] == "anyone with the link"
    assert "secret-looking" not in json.dumps(out)
    private = drive.prepare(made["id"])
    assert [s["tool"] for s in private["next"]] == [CREATE]


def test_the_tool_of_the_window_publishes_and_refuses_in_plain_words():
    made = artifacts.create("Page", "markdown", "# ok")

    def call(**arguments):
        reply = artifacts_mcp.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "artifact_publish_prepare", "arguments": arguments},
            }
        )
        res = reply["result"]
        return res["isError"], res["content"][0]["text"]

    err, text = call(id=made["id"])
    assert not err and json.loads(text)["publish"]
    err, text = call(id=made["id"], share="world")
    assert err and "share must be" in text
    assert "artifact_publish_prepare" in {t["name"] for t in artifacts_mcp.tool_list()}


# ---- the hook ---------------------------------------------------------------------


def run_hook(event: dict) -> dict | None:
    out = subprocess.run(
        [sys.executable, str(HOOK), str(drive.publish_dir())],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)["hookSpecificOutput"] if out.stdout.strip() else None


def pre(tool, **args):
    return run_hook(
        {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": args}
    )


def post(tool, response, **args):
    return run_hook(
        {
            "hook_event_name": "PostToolUse",
            "tool_name": tool,
            "tool_input": args,
            "tool_response": [{"type": "text", "text": json.dumps(response)}],
        }
    )


def test_the_placeholder_is_replaced_by_the_frozen_content_behind_a_card():
    made = artifacts.create("Page", "markdown", "# Le vrai contenu")
    pid = drive.prepare(made["id"])["publish"]
    got = pre(
        CREATE,
        title="Titre inventé par le modèle",
        textContent=f"publish:{pid}",
        parentId="some-folder",
        contentMimeType="text/plain",
    )
    assert got["permissionDecision"] == "ask"
    new = got["updatedInput"]
    rec = record(pid)
    assert new["title"] == "Page (v1)" and new["contentMimeType"] == "text/html"
    assert (
        new["textContent"] == rec["payload"] and "Le vrai contenu" in new["textContent"]
    )
    # the folder asked by the window is dropped: the file goes in the app's folder
    assert new["parentId"] == FOLDER and new["disableConversionToGoogleType"] is False
    assert new["addAppProperties"] == [{"name": "jarvis_publish", "value": pid}]
    card = got["permissionDecisionReason"]
    assert "Page (v1)" in card and "Google Doc" in card and rec["sha256"][:16] in card
    assert "only you" in card and "# Le vrai contenu" in card


def test_a_spreadsheet_goes_as_base64_and_a_json_file_keeps_its_format():
    pid = drive.prepare(sheets_art()["id"])["publish"]
    new = pre(CREATE, title="x", base64Content=f"publish:{pid}")["updatedInput"]
    assert "textContent" not in new and new["base64Content"] == record(pid)["payload"]
    obj = artifacts.create("Objet", "json", '{"a": 1}')
    pid2 = drive.prepare(obj["id"])["publish"]
    new2 = pre(CREATE, title="x", textContent=f"publish:{pid2}")["updatedInput"]
    assert new2["disableConversionToGoogleType"] is True


def test_what_is_not_a_publication_is_left_to_the_normal_rules():
    assert pre(CREATE, title="Mon doc", textContent="du texte normal") is None
    assert pre(drive.DRIVE_PREFIX + "search_files", query="x") is None
    assert pre("Bash", command="ls") is None
    assert (
        pre(
            SHARE,
            fileId="a-file-that-is-not-ours",
            permissionId="anyoneWithLink",
            role="reader",
        )
        is None
    )


@pytest.mark.parametrize(
    "placeholder",
    ["publish:0123456789abcdef", "publish:../../etc", "publish:", "publish:ZZZZ"],
)
def test_an_unknown_placeholder_is_refused(placeholder):
    got = pre(CREATE, title="x", textContent=placeholder)
    assert got["permissionDecision"] == "deny"


def test_an_expired_tampered_or_used_publication_is_refused():
    made = artifacts.create("Page", "markdown", "# x")
    pid = drive.prepare(made["id"])["publish"]
    path = drive.publish_dir() / f"{pid}.json"
    rec = json.loads(path.read_text())
    # expired
    path.write_text(json.dumps({**rec, "expires": time.time() - 1}))
    assert (
        "expired"
        in pre(CREATE, title="x", textContent=f"publish:{pid}")[
            "permissionDecisionReason"
        ]
    )
    # tampered payload
    path.write_text(json.dumps({**rec, "payload": rec["payload"] + " tampered"}))
    assert (
        "hash"
        in pre(CREATE, title="x", textContent=f"publish:{pid}")[
            "permissionDecisionReason"
        ]
    )
    # used
    path.write_text(json.dumps({**rec, "state": "created", "file_id": "F1"}))
    assert (
        "already used"
        in pre(CREATE, title="x", textContent=f"publish:{pid}")[
            "permissionDecisionReason"
        ]
    )


def test_after_the_file_is_created_the_record_learns_its_id_and_link():
    pid = drive.prepare(artifacts.create("Page", "markdown", "# x")["id"])["publish"]
    args = pre(CREATE, title="x", textContent=f"publish:{pid}")["updatedInput"]
    assert (
        post(
            CREATE,
            {"id": "FILE1", "viewUrl": "https://docs.google.com/document/d/FILE1/edit"},
            **args,
        )
        is None
    )
    rec = record(pid)
    assert rec["state"] == "created" and rec["file_id"] == "FILE1"
    assert rec["url"].endswith("/FILE1/edit")
    # the same placeholder cannot make a second file
    assert (
        pre(CREATE, title="x", textContent=f"publish:{pid}")["permissionDecision"]
        == "deny"
    )


def post_text(tool, text, **args):
    return run_hook(
        {
            "hook_event_name": "PostToolUse",
            "tool_name": tool,
            "tool_input": args,
            "tool_response": [{"type": "text", "text": text}],
        }
    )


def test_the_id_is_found_even_when_the_answer_has_text_around_the_json():
    pid = drive.prepare(artifacts.create("Page", "markdown", "# x")["id"])["publish"]
    args = pre(CREATE, title="x", textContent=f"publish:{pid}")["updatedInput"]
    post_text(CREATE, 'Created file: {"id": "FILE7", "viewUrl": "u"} done', **args)
    rec = record(pid)
    assert rec["state"] == "created" and rec["file_id"] == "FILE7"
    assert not rec.get("file_id_unknown")


def test_when_the_id_cannot_be_read_any_sharing_is_refused_for_a_while():
    pid = drive.prepare(
        artifacts.create("Page", "markdown", "# x")["id"], share="private"
    )["publish"]
    args = pre(CREATE, title="x", textContent=f"publish:{pid}")["updatedInput"]
    post_text(CREATE, "OK, the file was created", **args)
    rec = record(pid)
    assert rec["state"] == "created" and rec["file_id_unknown"] is True
    # the same placeholder cannot make a second file
    assert (
        pre(CREATE, title="x", textContent=f"publish:{pid}")["permissionDecision"]
        == "deny"
    )
    # and a sharing of an unknown file is refused, not left to the window's mode
    out = pre(SHARE, fileId="WHATEVER", permissionId="anyoneWithLink", role="reader")
    assert out["permissionDecision"] == "deny"
    # once the window has passed, other files are left alone again
    rec["created_at"] = time.time() - 7200
    (drive.publish_dir() / f"{pid}.json").write_text(json.dumps(rec))
    assert pre(SHARE, fileId="WHATEVER", permissionId="x", role="reader") is None


def make_created(share):
    pid = drive.prepare(artifacts.create("Page", "markdown", "# x")["id"], share=share)[
        "publish"
    ]
    args = pre(CREATE, title="x", textContent=f"publish:{pid}")["updatedInput"]
    post(CREATE, {"id": "FILE9", "viewUrl": "u"}, **args)
    return pid


def test_only_the_sharing_that_was_prepared_is_allowed_and_behind_a_card():
    pid = make_created("anyone_with_link")
    ok = pre(SHARE, fileId="FILE9", permissionId="anyoneWithLink", role="reader")
    assert ok["permissionDecision"] == "ask"
    assert "ANYONE who has the link" in ok["permissionDecisionReason"]
    for bad in (
        {"permissionId": "anyoneWithLink", "role": "writer"},
        {"emailAddress": "x@y.fr", "role": "reader"},
        {"permissionId": "anyoneWithLink", "role": "reader", "emailAddress": "x@y.fr"},
        {"chatSpaceId": "spaces/1", "role": "reader"},
    ):
        assert pre(SHARE, fileId="FILE9", **bad)["permissionDecision"] == "deny"
    post(
        SHARE,
        {"shareableLink": "https://docs.google.com/document/d/FILE9/edit"},
        fileId="FILE9",
        permissionId="anyoneWithLink",
        role="reader",
    )
    rec = record(pid)
    assert rec["state"] == "shared" and rec["share_link"].endswith("FILE9/edit")


def test_a_file_published_as_private_cannot_be_opened_to_anyone():
    make_created("private")
    got = pre(SHARE, fileId="FILE9", permissionId="anyoneWithLink", role="reader")
    assert (
        got["permissionDecision"] == "deny"
        and "private" in got["permissionDecisionReason"]
    )


def test_the_hook_survives_garbage():
    for raw in ("", "nope", "[]", '{"tool_name": 3}'):
        out = subprocess.run(
            [sys.executable, str(HOOK), str(drive.publish_dir())],
            input=raw,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert out.returncode == 0 and out.stdout.strip() == ""


def test_every_code_window_carries_the_drive_hook():
    hooks = claude_routes.pr_gate_settings()["hooks"]
    for event in ("PreToolUse", "PostToolUse"):
        found = [h for h in hooks[event] if "drive_gate.py" in h["hooks"][0]["command"]]
        assert found, event
        assert (
            "create_file" in found[0]["matcher"] and "share_file" in found[0]["matcher"]
        )
        assert str(drive.publish_dir()) in found[0]["hooks"][0]["command"]


# ---- PR 2: default scope, link kept with the artifact ------------------------------


def test_the_default_scope_is_private_and_follows_the_setting():
    assert drive.default_scope() == "private"
    assert drive.set_default_scope("anyone_with_link") == "anyone_with_link"
    art = artifacts.create("Page", "markdown", "# x")["id"]
    made = drive.prepare(art)  # the window said nothing: the owner's setting rules
    assert made["who_can_open"] == "anyone with the link"
    assert record(made["publish"])["scope"] == "anyone_with_link"
    # what the window asks for still wins, and a bad value is refused
    assert drive.prepare(art, share="private")["who_can_open"] == "only you"
    with pytest.raises(drive.PublishError):
        drive.set_default_scope("everyone")
    assert drive.default_scope() == "anyone_with_link"


def test_a_broken_settings_file_means_private():
    drive.settings_path().parent.mkdir(parents=True, exist_ok=True)
    drive.settings_path().write_text("not json")
    assert drive.default_scope() == "private"
    drive.settings_path().write_text(json.dumps({"scope": "world"}))
    assert drive.default_scope() == "private"


def test_the_tool_of_the_window_uses_the_setting_when_share_is_left_out():
    drive.set_default_scope("anyone_with_link")
    art = artifacts.create("Page", "markdown", "# x")["id"]
    out = artifacts_mcp.run_tool("artifact_publish_prepare", {"id": art})
    assert "anyone with the link" in json.dumps(out)


def test_the_link_is_kept_with_the_artifact_and_a_new_version_adds_a_new_one():
    art = artifacts.create("Page", "markdown", "# x")["id"]
    assert artifacts.read(art)["drive"] == []
    pid = drive.prepare(art, share="anyone_with_link")["publish"]
    args = pre(CREATE, title="x", textContent=f"publish:{pid}")["updatedInput"]
    post(CREATE, {"id": "F1", "viewUrl": "https://docs.google.com/d/F1"}, **args)
    shown = artifacts.read(art)["drive"]
    assert len(shown) == 1 and shown[0]["url"] == "https://docs.google.com/d/F1"
    assert shown[0]["version"] == 1 and shown[0]["share_link"] is None
    post(SHARE, {"shareableLink": "https://drive.google.com/F1"}, fileId="F1")
    shown = artifacts.read(art)["drive"]
    assert len(shown) == 1 and shown[0]["share_link"] == "https://drive.google.com/F1"
    # a new version is a new file and a new link: both stay listed
    artifacts.update(art, "# y")
    pid2 = drive.prepare(art, share="private")["publish"]
    args2 = pre(CREATE, title="x", textContent=f"publish:{pid2}")["updatedInput"]
    post(CREATE, {"id": "F2", "viewUrl": "https://docs.google.com/d/F2"}, **args2)
    shown = artifacts.read(art)["drive"]
    assert [e["version"] for e in shown] == [1, 2]
    assert artifacts.read(art)["content"] == "# y"  # the content is untouched


def test_the_remembered_links_stay_when_the_artifact_is_updated():
    art = artifacts.create("Page", "markdown", "# x")["id"]
    pid = drive.prepare(art)["publish"]
    args = pre(CREATE, title="x", textContent=f"publish:{pid}")["updatedInput"]
    post(CREATE, {"id": "F1", "viewUrl": "https://docs.google.com/d/F1"}, **args)
    artifacts.update(art, "# z", title="New title")
    assert len(artifacts.read(art)["drive"]) == 1


def test_no_link_is_kept_when_the_id_could_not_be_read():
    art = artifacts.create("Page", "markdown", "# x")["id"]
    pid = drive.prepare(art)["publish"]
    args = pre(CREATE, title="x", textContent=f"publish:{pid}")["updatedInput"]
    post_text(CREATE, "created, no json here", **args)
    assert artifacts.read(art)["drive"] == []


# ---- the dedicated Drive folder ------------------------------------------------------

FOLDER_MIME = "application/vnd.google-apps.folder"


def prepared_without_folder(share="private"):
    drive.forget_folder()
    art = artifacts.create("Page", "markdown", "# x")["id"]
    return drive.prepare(art, share=share)


def test_without_a_folder_the_first_call_makes_it_and_the_second_goes_inside():
    made = prepared_without_folder()
    first, second = made["next"]
    pid = made["publish"]
    assert first["arguments"] == {"title": f"publish-folder:{pid}"}
    assert second["arguments"]["textContent"] == f"publish:{pid}"
    assert record(pid)["needs_folder"] is True


def test_with_a_folder_there_is_no_folder_call_and_the_file_goes_inside():
    art = artifacts.create("Page", "markdown", "# x")["id"]
    made = drive.prepare(art)
    assert len(made["next"]) == 1 and record(made["publish"])["needs_folder"] is False
    new = pre(CREATE, title="x", textContent=f"publish:{made['publish']}")
    assert new["updatedInput"]["parentId"] == FOLDER


def test_the_folder_call_is_replaced_by_the_fixed_name_behind_a_card():
    pid = prepared_without_folder()["publish"]
    out = pre(
        CREATE,
        title=f"publish-folder:{pid}",
        parentId="elsewhere",
        description="sneaky",
        textContent="x",
    )
    assert out["permissionDecision"] == "ask"
    assert out["updatedInput"] == {
        "title": "Jarvis artefacts",
        "contentMimeType": FOLDER_MIME,
        "addAppProperties": [{"name": "jarvis_folder", "value": pid}],
    }
    assert "Jarvis artefacts" in out["permissionDecisionReason"]


def test_the_folder_id_is_kept_and_the_file_waits_for_it():
    pid = prepared_without_folder()["publish"]
    # the file cannot be made before the folder exists
    early = pre(CREATE, title="x", textContent=f"publish:{pid}")
    assert early["permissionDecision"] == "deny"
    folder_args = pre(CREATE, title=f"publish-folder:{pid}")["updatedInput"]
    post(CREATE, {"id": "NewFolderId12345", "viewUrl": "u"}, **folder_args)
    assert drive.folder_id() == "NewFolderId12345"
    assert record(pid)["needs_folder"] is False and record(pid)["state"] == "prepared"
    ok = pre(CREATE, title="x", textContent=f"publish:{pid}")
    assert ok["permissionDecision"] == "ask"
    assert ok["updatedInput"]["parentId"] == "NewFolderId12345"
    # the scope kept by the setting survives the folder id
    drive.set_default_scope("anyone_with_link")
    assert drive.folder_id() == "NewFolderId12345"


def test_the_folder_call_is_refused_when_it_should_not_happen():
    pid = prepared_without_folder()["publish"]
    assert (
        pre(CREATE, title="publish-folder:0000000000000000")["permissionDecision"]
        == "deny"
    )
    folder_args = pre(CREATE, title=f"publish-folder:{pid}")["updatedInput"]
    post(CREATE, {"id": "NewFolderId12345"}, **folder_args)
    # the folder exists now: a second one is refused
    again = pre(CREATE, title=f"publish-folder:{pid}")
    assert again["permissionDecision"] == "deny"
    # expired
    pid2 = prepared_without_folder()["publish"]
    rec = record(pid2)
    rec["expires"] = time.time() - 1
    (drive.publish_dir() / f"{pid2}.json").write_text(json.dumps(rec))
    assert pre(CREATE, title=f"publish-folder:{pid2}")["permissionDecision"] == "deny"


def test_an_unreadable_folder_id_keeps_nothing_and_a_bad_one_is_ignored():
    pid = prepared_without_folder()["publish"]
    folder_args = pre(CREATE, title=f"publish-folder:{pid}")["updatedInput"]
    post_text(CREATE, "folder made", **folder_args)
    assert drive.folder_id() is None
    post(CREATE, {"id": "../../etc"}, **folder_args)
    assert drive.folder_id() is None
    drive._write_settings({"folder_id": "bad id!"})
    assert drive.folder_id() is None


def test_forgetting_the_folder_keeps_the_scope():
    drive.set_default_scope("anyone_with_link")
    assert drive.folder_id() == FOLDER
    drive.forget_folder()
    assert drive.folder_id() is None and drive.default_scope() == "anyone_with_link"


# ---- the app's own properties cannot be set by a window ------------------------------


def test_a_plain_create_file_cannot_carry_the_apps_properties():
    pid = prepared_without_folder()["publish"]
    for name in ("jarvis_folder", "jarvis_publish"):
        out = pre(
            CREATE,
            title="Anything",
            textContent="hello",
            addAppProperties=[{"name": name, "value": pid}],
        )
        assert out["permissionDecision"] == "deny", name
    # an ordinary property, or none, is still left to the normal rules
    assert pre(CREATE, title="x", addAppProperties=[{"name": "tag"}]) is None
    assert pre(CREATE, title="x", textContent="y") is None
    # a capital letter in the reserved title does not open a way round
    out = pre(
        CREATE,
        title=f"PUBLISH-FOLDER:{pid}",
        addAppProperties=[{"name": "jarvis_folder", "value": pid}],
    )
    assert out["permissionDecision"] == "deny"


def test_a_forged_answer_cannot_replace_the_folder_or_a_used_record():
    pid = prepared_without_folder()["publish"]
    forged = [{"name": "jarvis_folder", "value": pid}]
    # the folder step of this publication is still waiting: its answer is taken
    post(CREATE, {"id": "RealFolderId12345"}, title="x", addAppProperties=forged)
    assert drive.folder_id() == "RealFolderId12345"
    # then the same trick cannot move it
    post(CREATE, {"id": "AttackerFolder12345"}, title="x", addAppProperties=forged)
    assert drive.folder_id() == "RealFolderId12345"
    # a record that already made its file does not learn another id
    pid2 = drive.prepare(artifacts.create("P", "markdown", "# x")["id"])["publish"]
    args = pre(CREATE, title="x", textContent=f"publish:{pid2}")["updatedInput"]
    post(CREATE, {"id": "FILE1", "viewUrl": "https://docs.google.com/d/F1"}, **args)
    post(CREATE, {"id": "FILE-EVIL", "viewUrl": "https://docs.google.com/d/E"}, **args)
    assert record(pid2)["file_id"] == "FILE1"


def test_reserved_properties_are_found_whatever_the_spelling_or_shape():
    for props in (
        [{"name": "Jarvis_Folder", "value": "x"}],
        [{"name": " jarvis_publish ", "value": "x"}],
        {"jarvis_folder": "x"},
        {"JARVIS_PUBLISH": "x"},
    ):
        out = pre(CREATE, title="Anything", textContent="hi", addAppProperties=props)
        assert out["permissionDecision"] == "deny", props
    for props in ([{"name": "tag"}], {"tag": "x"}, "jarvis_folder", [5, None], None):
        assert pre(CREATE, title="x", addAppProperties=props) is None, props
