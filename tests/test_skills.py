"""Tests for skill discovery (load_skills) and the minimal frontmatter parser."""

import pytest
from pathlib import Path
from tap.skills import load_skills, Skill, _split_frontmatter


def _make_skill(root: Path, name: str, body: str):
    d = root / name; d.mkdir(parents=True)
    (d / "SKILL.md").write_text(body, encoding="utf-8")
    return d / "SKILL.md"


def test_loads_skill_with_frontmatter_description(tmp_path):
    # Non-ASCII on purpose: SKILL.md must be read as UTF-8, not the Windows
    # default codepage (cp1252), which would garble these characters.
    _make_skill(tmp_path, "security-review",
                "---\ndescription: Review a diff for security holes — café, naïve, 日本語.\n---\n# body\ndo something")
    skills = load_skills([tmp_path])
    assert len(skills) == 1
    assert skills[0].name == "security-review"
    assert skills[0].description == "Review a diff for security holes — café, naïve, 日本語."
    assert skills[0].path.is_absolute()
    assert skills[0].path.name == "SKILL.md"


def test_name_comes_from_dir_not_frontmatter(tmp_path):
    _make_skill(tmp_path, "real-dir-name",
                "---\nname: fake-name\ndescription: x\n---\nbody")
    skills = load_skills([tmp_path])
    assert skills[0].name == "real-dir-name"   # the directory name wins over `name:`


def test_description_fallback_when_no_frontmatter(tmp_path):
    _make_skill(tmp_path, "no-fm", "# Skill Title\ncontent")
    skills = load_skills([tmp_path])
    assert skills[0].description == "Skill Title"   # first line, without the '#'


def test_precedence_later_root_overrides(tmp_path):
    user = tmp_path / "user"; project = tmp_path / "project"
    _make_skill(user, "dup", "---\ndescription: USER COPY\n---\n")
    _make_skill(project, "dup", "---\ndescription: PROJECT COPY\n---\n")
    # Roots are listed from lowest to highest precedence: user first, then project.
    skills = load_skills([user, project])
    assert len(skills) == 1
    assert skills[0].description == "PROJECT COPY"


def test_skips_dir_without_skill_md_and_bare_md(tmp_path):
    (tmp_path / "not-a-skill").mkdir()               # directory without SKILL.md
    (tmp_path / "loose.md").write_text("bare md at the root", encoding="utf-8")  # .md not inside a skill directory
    _make_skill(tmp_path, "valid", "---\ndescription: ok\n---\n")
    skills = load_skills([tmp_path])
    assert [s.name for s in skills] == ["valid"]


def test_nonexistent_root_is_ignored(tmp_path):
    assert load_skills([tmp_path / "does-not-exist"]) == []


def test_split_frontmatter_unclosed_is_ignored():
    meta, body = _split_frontmatter("---\ndescription: x\nno closing marker")
    assert meta == {}   # opened but never closed -> treated as no frontmatter


def test_sorted_by_name(tmp_path):
    for n in ["zebra", "alpha", "mike"]:
        _make_skill(tmp_path, n, f"---\ndescription: {n}\n---\n")
    names = [s.name for s in load_skills([tmp_path])]
    assert names == ["alpha", "mike", "zebra"]
