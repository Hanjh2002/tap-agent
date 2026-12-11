

from __future__ import annotations

from tap.harness import ToolExecutor


def classify(command: str) -> str:
    return "ask"


def make_permission_executor(inner, ask) -> ToolExecutor:
    return inner


def ask_in_terminal(command: str) -> bool:
    print(f"[tap] The model wants to run a shell command:\n   {command}\nRun it? [y/N] ")

    try:
        answer = input("please enter [y/N]")
    except EOFError:
        print("(no answer, not running)")
        return False

    return answer.strip().lower() in {"y", "yes"}
