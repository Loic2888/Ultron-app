"""The hook that makes changes to existing skills ask, in every permission mode."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from openjarvis.server import claude_routes
from openjarvis.server import memory_skills as ms
from openjarvis.server.hooks import skills_gate as gate


@pytest.fixture()
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    return ms.ensure_skills()


def event(tool, path):
    return {"tool_name": tool, "tool_input": {"file_path": str(path)}}


def asks(answer):
    return answer["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_editing_or_overwriting_an_existing_skill_asks(root):
    skill = root / "tests" / "lancer" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: lancer\n---\n")
    for tool in ("Write", "Edit", "MultiEdit"):
        assert asks(gate.decide(event(tool, skill), root))
    # adding a file to a finished skill, or a new category, or a bad name: ask too
    assert asks(gate.decide(event("Write", skill.parent / "extra.md"), root))
    assert asks(gate.decide(event("Write", root / "nouvelle" / "x" / "SKILL.md"), root))
    assert asks(
        gate.decide(event("Write", root / "tests" / "Bad Name" / "SKILL.md"), root)
    )
    assert asks(gate.decide(event("Write", root / "tests" / "x" / "run.py"), root))


def test_a_new_skill_and_the_indexes_go_through(root):
    assert (
        gate.decide(event("Write", root / "tests" / "nouveau" / "SKILL.md"), root)
        is None
    )
    assert gate.decide(event("Edit", root / "INDEX.md"), root) is None
    assert gate.decide(event("Edit", root / "tests" / "INDEX.md"), root) is None
    assert gate.decide(event("Edit", root / "inconnue" / "INDEX.md"), root) is not None


def test_what_is_not_about_skills_is_left_alone(root, tmp_path):
    assert gate.decide(event("Write", tmp_path / "repo" / "a.py"), root) is None
    assert (
        gate.decide({"tool_name": "Bash", "tool_input": {"command": "rm -rf"}}, root)
        is None
    )
    assert (
        gate.decide({"tool_name": "Write", "tool_input": {"file_path": "rel.md"}}, root)
        is None
    )
    assert gate.decide({"tool_name": "Write", "tool_input": "x"}, root) is None


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_a_link_into_the_skills_folder_is_seen(root, tmp_path):
    skill = root / "tests" / "lancer" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("x")
    link = tmp_path / "shortcut.md"
    link.symlink_to(skill)
    assert asks(gate.decide(event("Write", link), root))


def test_same_rule_as_the_one_in_decide(root):
    """`memory_skills.allows` (decide) and the hook must never drift apart."""
    existing = root / "tests" / "lancer" / "SKILL.md"
    existing.parent.mkdir(parents=True)
    existing.write_text("x")
    paths = [
        root / "tests" / "nouveau" / "SKILL.md",
        root / "tests" / "nouveau" / "exemple.md",
        existing,
        existing.parent / "extra.md",
        root / "INDEX.md",
        root / "tests" / "INDEX.md",
        root / "inconnue" / "INDEX.md",
        root / "nouvelle" / "x" / "SKILL.md",
        root / "tests" / "Bad Name" / "SKILL.md",
        root / "tests" / "x.md",
        root / "tests" / "a" / "b" / "SKILL.md",
        root / "tests" / "x" / "run.py",
    ]
    for tool in ("Write", "Edit", "MultiEdit"):
        for path in paths:
            alone = ms.allows(tool, {"file_path": str(path)})
            assert gate.may_write_alone(tool, str(path), root) == alone, (tool, path)


def test_as_a_script_and_in_the_window_settings(root):
    skill = root / "tests" / "lancer" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("x")
    run = subprocess.run(
        [sys.executable, gate.__file__, str(root)],
        input=json.dumps(event("Edit", skill)),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(run.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"
    broken = subprocess.run(
        [sys.executable, gate.__file__, str(root)],
        input="nope",
        capture_output=True,
        text=True,
    )
    assert broken.returncode == 0 and broken.stdout == ""
    hooks = claude_routes.pr_gate_settings()["hooks"]["PreToolUse"]
    ours = [h for h in hooks if "skills_gate.py" in h["hooks"][0]["command"]]
    assert ours and ours[0]["matcher"] == "Write|Edit|MultiEdit|NotebookEdit|Bash"
    assert str(ms.skills_root()) in ours[0]["hooks"][0]["command"]


def bash(command):
    return {"tool_name": "Bash", "tool_input": {"command": command}}


class TestBash:
    def test_commands_that_change_a_skill_ask(self, root):
        folder = root / "tests" / "lancer"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("x")
        target = folder / "SKILL.md"
        for command in (
            f"cp evil.md {target}",
            f"mv evil.md {target}",
            f"sed -i 's/x/y/' {target}",
            f"echo hacked > {target}",
            f"echo more >> {target}",
            f"cat new | tee {target}",
            f"python3 -c \"open('{target}','w').write('z')\"",
            f"rm {target}",
            f"cd {folder} && cp /tmp/e.md SKILL.md",
            "cp evil.md ~/.openjarvis/memory/skills/tests/lancer/SKILL.md",
            "echo x > $HOME/.openjarvis/memory/skills/tests/lancer/SKILL.md",
            f"find {root} -name SKILL.md -delete",
            f"find {root} -name SKILL.md -exec sed -i s/a/b/ {{}} +",
            f"cat {target}; rm {target}",
            f"cat {target} > /tmp/copy.md",
        ):
            assert asks(gate.decide(bash(command), root)), command

    def test_plain_reads_and_unrelated_commands_go_through(self, root):
        folder = root / "tests" / "lancer"
        folder.mkdir(parents=True)
        for command in (
            f"cat {folder}/SKILL.md",
            f"ls {root}",
            f"grep -rn pytest {root}/tests",
            f"head -20 {root}/INDEX.md",
            f"find {root} -name SKILL.md",
            "ls -la ~/.openjarvis/memory/skills",
            "git status",
            "cp a.txt b.txt",
            "sed -i s/a/b/ src/app.py",
            "echo hi > notes/out.txt",
        ):
            assert gate.decide(bash(command), root) is None, command
        assert gate.decide({"tool_name": "Bash", "tool_input": "x"}, root) is None
        assert gate.decide({"tool_name": "Bash"}, root) is None

    def test_a_hook_that_cannot_read_its_input_still_asks_for_skills(self, root):
        folder = root / "tests" / "lancer"
        folder.mkdir(parents=True)
        # broken JSON that still names the skills folder: ask, never fail open
        broken = (
            '{"tool_name": "Bash", "tool_input": {"command": "cp x '
            + str(folder)
            + "/SKILL.md"
        )
        run = subprocess.run(
            [sys.executable, gate.__file__, str(root)],
            input=broken,
            capture_output=True,
            text=True,
        )
        assert run.returncode == 0
        assert (
            json.loads(run.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"
        )
        # ... and broken input that has nothing to do with skills stays silent
        quiet = subprocess.run(
            [sys.executable, gate.__file__, str(root)],
            input="{broken",
            capture_output=True,
            text=True,
        )
        assert quiet.returncode == 0 and quiet.stdout == ""

    def test_the_window_settings_send_bash_to_the_hook(self):
        hooks = claude_routes.pr_gate_settings()["hooks"]["PreToolUse"]
        ours = [h for h in hooks if "skills_gate.py" in h["hooks"][0]["command"]]
        assert "Bash" in ours[0]["matcher"].split("|")


BYPASSES = [
    # the folder spelled another way: the shell sees the same path
    "cp evil.md {m}//skills/tests/lancer/SKILL.md",
    "cp evil.md {m}/./skills/tests/lancer/SKILL.md",
    'cp evil.md {m}/"skills"/tests/lancer/SKILL.md',
    "cp evil.md {m}/'skills'/tests/lancer/SKILL.md",
    "cp evil.md {m}/ski\\lls/tests/lancer/SKILL.md",
    "cp evil.md {m}/skil?/tests/lancer/SKILL.md",
    "cp evil.md ~/.openjarvis/memory/SKILLS/tests/lancer/SKILL.md",
    "P=~/.openjarvis/memory; cp evil.md $P/x",
    # readers that write
    "sort -o {m}/skills/tests/lancer/SKILL.md in.txt",
    "tree -o {m}/skills/out.md",
    "find . -name x -execdir cp evil.md {m}/skills/a.md ;",
    "find . -ok cp evil.md {m}/skills/a.md ;",
    "rg --pre cp x {m}/skills",
    "find {m}/skills -fls /tmp/out",
    "ls {m}/skills --output=x",
]


@pytest.mark.parametrize("template", BYPASSES)
def test_commands_that_reach_the_skills_folder_in_disguise_ask(root, template):
    command = template.format(m=str(root.parent))
    assert asks(gate.decide(bash(command), root)), command


def test_cd_from_the_memory_folder_then_a_relative_path_asks(root):
    repo_memory = root.parent / "Ultron-app"
    repo_memory.mkdir()
    cd_then_cp = {
        "tool_name": "Bash",
        "tool_input": {"command": "cp evil.md ../skills/tests/lancer/SKILL.md"},
        "cwd": str(repo_memory),
    }
    assert asks(gate.decide(cd_then_cp, root))
    reading = {**cd_then_cp, "tool_input": {"command": "cat ../skills/INDEX.md"}}
    assert gate.decide(reading, root) is None
    # the same command from an ordinary repo folder is none of our business
    elsewhere = {**cd_then_cp, "cwd": str(root.parent.parent / "some-repo")}
    elsewhere["tool_input"] = {"command": "cp a.txt b.txt"}
    assert gate.decide(elsewhere, root) is None


def test_harmless_forms_of_reading_do_not_ask(root):
    for command in (
        f"grep -i pytest {root}/tests",
        f"grep -o 'pytest' {root}/INDEX.md",
        f"grep 'a|b' {root}/INDEX.md",
        f'grep -rn "a;b" {root}',
        f"cat {root}/INDEX.md 2>/dev/null",
        f"ls {root} 2>&1",
        f"sort {root}/INDEX.md",
    ):
        assert gate.decide(bash(command), root) is None, command
    # ... but the readers that write are not "reading"
    for command in (f"sort -o out {root}/INDEX.md", f"uniq {root}/INDEX.md out"):
        assert asks(gate.decide(bash(command), root)), command
