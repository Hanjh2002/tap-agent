import sys
from pathlib import Path
from tap.tools.bash import BashTool


def test_bash_survives_invalid_bytes_without_crashing(tmp_path):
    """Output bytes that cannot be decoded do NOT crash the tool.

    Regression for the original Windows bug: 0x9d and 0x8f are undefined in
    cp1252, so decoding the output raised in subprocess's reader thread.
    With errors="replace" they become U+FFFD and the rest of the output survives.
    """
    tool = BashTool(project_root=tmp_path)
    # sys.executable is the running interpreter, so the test works on Windows
    # ('python.exe') and Linux ('python3') without hard-coding a name.
    payload = "import sys; sys.stdout.buffer.write(b'\\x9d\\x8f hello')"
    cmd = f'"{sys.executable}" -c "{payload}"'
    result = tool._run(tool.args_model(command=cmd))
    assert result.ok is True            # exit code 0, no crash
    assert "hello" in result.output     # the ASCII part survives
    assert "\ufffd" in result.output    # undecodable bytes -> replacement char


def test_bash_normal_ascii_output_works(tmp_path):
    """Plain ASCII output comes through unchanged (ASCII is the same in every codepage)."""
    tool = BashTool(project_root=tmp_path)
    result = tool._run(tool.args_model(command="echo hello world"))
    assert result.ok is True
    assert "hello world" in result.output
    