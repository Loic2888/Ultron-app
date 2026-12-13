"""Skills sorted by category: structure, what a window may do alone, the routes."""

from __future__ import annotations

import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server import memory_skills as ms
from openjarvis.server import workspace_routes as wr

SKILL = (
    "---\nname: lancer-les-tests\ndescription: quand lancer pytest\n"
    "created_by: window\ncreated_at: 2026-12-12\n---\n\n# Lancer les tests\n"
)


@pytest.fixture()
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    return ms.ensure_skills()


def make_skill(root, category="tests", name="lancer-les-tests", text=SKILL):
    folder = root / category / name
    folder.mkdir(parents=True)
    (folder / ms.SKILL_FILE).write_text(text)
    return folder / ms.SKILL_FILE


def test_the_folder_starts_with_two_levels_of_index(root):
    top = (root / "INDEX.md").read_text()
    for name in ms.SEED_CATEGORIES:
        assert f"`{name}/`" in top
        assert (root / name / "INDEX.md").is_file()
    assert ms.ensure_skills() == root  # idempotent
    (root / "INDEX.md").write_text("mine")
    ms.ensure_skills()
    assert (root / "INDEX.md").read_text() == "mine"  # never overwritten


def test_listing_and_reading(root):
    make_skill(root)
    cats = {c["category"]: c for c in ms.list_skills()}
    assert set(cats) == set(ms.SEED_CATEGORIES)
    skill = cats["tests"]["skills"][0]
    assert skill["name"] == "lancer-les-tests"
    assert skill["description"] == "quand lancer pytest"
    assert skill["created_by"] == "window" and skill["created_at"] == "2026-12-12"
    assert "# Lancer les tests" in ms.read_skill("tests", "lancer-les-tests")
    assert ms.read_skill("tests", "../x") is None
    assert ms.read_skill("tests", "absent") is None
    assert ms.read_skill("..", "x") is None


def test_search_stays_in_one_category(root):
    make_skill(root)
    make_skill(root, "git-et-pr", "ouvrir-une-pr", SKILL.replace("pytest", "gh pr"))
    assert [s["name"] for s in ms.search("tests", "pytest")] == ["lancer-les-tests"]
    assert ms.search("git-et-pr", "pytest") == []
    assert len(ms.search("", "")) == 2
    assert [s["name"] for s in ms.search("", "gh pr")] == ["ouvrir-une-pr"]


class TestWhatAWindowMayDoAlone:
    def test_it_creates_a_skill_in_an_existing_category(self, root):
        new = root / "tests" / "lancer-les-tests" / "SKILL.md"
        assert ms.allows("Write", {"file_path": str(new)})
        assert ms.allows("Read", {"file_path": str(new)})

    def test_it_never_changes_an_existing_skill(self, root):
        file = make_skill(root)
        for tool in ("Write", "Edit", "MultiEdit"):
            assert not ms.allows(tool, {"file_path": str(file)})
        # nor adds files to a finished skill
        assert not ms.allows("Write", {"file_path": str(file.parent / "extra.md")})
        assert ms.allows("Read", {"file_path": str(file)})

    def test_extra_files_while_the_skill_is_being_created(self, root):
        folder = root / "tests" / "nouveau"
        assert ms.allows("Write", {"file_path": str(folder / "exemple.md")})

    def test_the_indexes_may_be_kept_up_to_date(self, root):
        assert ms.allows("Edit", {"file_path": str(root / "INDEX.md")})
        assert ms.allows("Edit", {"file_path": str(root / "tests" / "INDEX.md")})
        assert not ms.allows("Edit", {"file_path": str(root / "inconnue" / "INDEX.md")})

    def test_a_new_category_or_a_bad_name_asks(self, root):
        assert not ms.allows(
            "Write", {"file_path": str(root / "nouvelle-cat" / "x" / "SKILL.md")}
        )
        assert not ms.allows(
            "Write", {"file_path": str(root / "tests" / "Bad Name" / "SKILL.md")}
        )
        assert not ms.allows(
            "Write", {"file_path": str(root / "tests" / "a" / "b" / "SKILL.md")}
        )
        assert not ms.allows("Write", {"file_path": str(root / "tests" / "x.md")})

    def test_nothing_else(self, root, tmp_path):
        new = root / "tests" / "x" / "SKILL.md"
        assert not ms.allows("Bash", {"command": "ls"})
        assert not ms.allows("Write", {"file_path": str(new).replace(".md", ".py")})
        assert not ms.allows("Write", {"file_path": str(tmp_path / "x.md")})
        assert not ms.allows("Write", {"file_path": "tests/x/SKILL.md"})  # relative
        assert not ms.allows("Write", {"file_path": str(root / ".." / "x.md")})
        assert not ms.allows("Write", "nope")

    @pytest.mark.skipif(os.name != "posix", reason="symlinks")
    def test_a_link_cannot_lead_out(self, root, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (root / "tests" / "lien").symlink_to(outside)
        assert not ms.allows(
            "Write", {"file_path": str(root / "tests" / "lien" / "SKILL.md")}
        )
        (root / "lien-cat").symlink_to(outside)
        assert not ms.allows(
            "Write", {"file_path": str(root / "lien-cat" / "x" / "SKILL.md")}
        )
        # a linked skill folder is not listed
        assert all(s["name"] != "lien" for s in ms.list_skills()[0]["skills"])


def test_oversized_or_linked_skill_files_are_not_read(root, tmp_path):
    big = make_skill(root, name="gros", text="x" * (ms.MAX_SKILL_BYTES + 1))
    assert ms.read_skill("tests", "gros") is None
    big.unlink()
    if os.name == "posix":
        target = tmp_path / "secret.md"
        target.write_text("secret")
        big.symlink_to(target)
        assert ms.read_skill("tests", "gros") is None


def test_the_prompt_teaches_the_two_level_search():
    text = ms.prompt()
    assert "INDEX.md" in text and "UNE catégorie" in text
    assert "SKILL.md" in text and "Accepter/Refuser" in text


def test_routes_need_the_token_and_serve_the_tree(root, tmp_path):
    from openjarvis.server import terminal_routes as tr

    make_skill(root)
    app = FastAPI()
    app.include_router(ms.create_skills_router())
    app.state.allowed_origins = ["http://localhost:5173"]
    app.state.bind_host = "127.0.0.1"
    client = TestClient(app, base_url="http://localhost:8010")
    good = {
        "origin": "http://localhost:5173",
        "host": "localhost:8010",
        wr.TOKEN_HEADER: tr.get_terminal_token(app),
    }
    assert client.get("/v1/memory/skills").status_code in (401, 403)
    tree = client.get("/v1/memory/skills", headers=good).json()
    assert any(c["category"] == "tests" and c["skills"] for c in tree["categories"])
    ok = client.get("/v1/memory/skills/tests/lancer-les-tests", headers=good)
    assert ok.status_code == 200 and "Lancer les tests" in ok.json()["text"]
    assert client.get("/v1/memory/skills/tests/absent", headers=good).status_code == 404
    assert client.get("/v1/memory/skills/tests/..%2Fx", headers=good).status_code in (
        404,
        422,
    )
    found = client.get("/v1/memory/skills/search?category=tests&q=pytest", headers=good)
    assert [s["name"] for s in found.json()["skills"]] == ["lancer-les-tests"]
    assert (
        client.get("/v1/memory/skills/search?category=../x", headers=good).status_code
        == 400
    )


def test_the_rule_is_in_the_seed_and_in_the_skills_prompt(tmp_path, monkeypatch):
    from openjarvis.server import repo_memory

    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    seeded = repo_memory.read_general_rules()  # a new installation writes the seed
    assert "crée un skill" in seeded and "Accepter/Refuser" in seeded
    text = ms.prompt()
    assert "QUAND créer" in text and "correction ponctuelle" in text
    assert "PROPOSE de" in text and "refusé, rien ne change" in text
    assert "crée un skill" in ms.RULE_TEXT


def test_improving_a_skill_always_asks(root):
    file = make_skill(root)
    assert not ms.allows("Edit", {"file_path": str(file)})  # refused => no change
    assert not ms.allows("Write", {"file_path": str(file)})
