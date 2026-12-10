"""Tests for skill roots (where skills are looked up, in what order) and for the
`read` tool reaching skills outside the project without opening anything else.
"""

import pytest
from pathlib import Path
from tap.skills import skill_roots, load_skills
from tap.tools.read import ReadTool


def test_skill_roots_precedence_order(tmp_path):
    home = tmp_path / "home"; project = tmp_path / "proj"
    roots = skill_roots(project, home=home)
    # Increasing precedence: user-generic -> user-tap -> project-generic -> project-tap
    assert roots == [
        home / ".agents" / "skills",
        home / ".tap" / "skills",
        project / ".agents" / "skills",
        project / ".tap" / "skills",
    ]


def test_project_tap_skill_overrides_user(tmp_path):
    home = tmp_path / "home"; project = tmp_path / "proj"
    roots = skill_roots(project, home=home)
    # A skill named 'x' exists in both user/.tap and project/.tap.
    (home / ".tap" / "skills" / "x").mkdir(parents=True)
    (home / ".tap" / "skills" / "x" / "SKILL.md").write_text(
        "---\ndescription: USER\n---\n", encoding="utf-8")
    (project / ".tap" / "skills" / "x").mkdir(parents=True)
    (project / ".tap" / "skills" / "x" / "SKILL.md").write_text(
        "---\ndescription: PROJECT\n---\n", encoding="utf-8")
    skills = load_skills(roots)
    assert len(skills) == 1
    assert skills[0].description == "PROJECT"   # the project copy wins


def test_read_CAN_read_skill_outside_project(tmp_path):
    """`read` can open a SKILL.md outside the project when its root is a skill root.

    User-level skills live under the home directory, so without this the model
    would see such a skill in the prompt but be unable to open it.
    """
    home = tmp_path / "home"; project = tmp_path / "proj"; project.mkdir()
    skdir = home / ".tap" / "skills" / "sec"; skdir.mkdir(parents=True)
    skill_file = skdir / "SKILL.md"
    # Non-ASCII on purpose: `read` must decode the file as UTF-8.
    skill_file.write_text("secret skill content — café, naïve", encoding="utf-8")

    roots = skill_roots(project, home=home)
    read = ReadTool(project_root=project, extra_read_roots=roots)

    result = read._run(read.args_model(path=str(skill_file)))
    assert result.ok is True
    assert "secret skill content — café, naïve" in result.output


def test_read_STILL_blocks_sensitive_files_outside(tmp_path):
    """Allowing skill roots does not open the rest of the machine: other files under
    home (SSH key, .bashrc) and system files stay blocked."""
    home = tmp_path / "home"; project = tmp_path / "proj"; project.mkdir()
    (home / ".tap" / "skills").mkdir(parents=True)
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_rsa").write_text("PRIVATE", encoding="utf-8")

    roots = skill_roots(project, home=home)
    read = ReadTool(project_root=project, extra_read_roots=roots)

    for bad in [str(home / ".ssh" / "id_rsa"), "/etc/passwd", str(home / ".bashrc")]:
        r = read._run(read.args_model(path=bad))
        assert r.ok is False   # blocked


def test_read_default_no_extra_roots_still_locked(tmp_path):
    """Backward compatibility: ReadTool(project_root) with no extra roots is still
    locked to the project."""
    project = tmp_path / "proj"; project.mkdir()
    outside = tmp_path / "outside.txt"; outside.write_text("x", encoding="utf-8")
    read = ReadTool(project_root=project)   # no extra_read_roots
    assert read._run(read.args_model(path=str(outside))).ok is False
    