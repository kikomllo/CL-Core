"""PreToolUse hook for the Claude chat sessions, launched by the CLI itself (see clClaudeChat.py's settings file), never run by hand.
Must stay quiet and never crash.

  --block-speak  refuse the standing "speak a summary" shell command, since the chat already speaks every answer itself.
"""
import json
import sys

BLOCK_MESSAGE = (
    "Blocked: the host application already reads your final answer aloud. "
    "Do not run the speak command; just answer normally in text."
)


def is_speak_command(stdin_text: str) -> bool:
    try:
        command = json.loads(stdin_text).get("tool_input", {}).get("command", "")
    except (json.JSONDecodeError, AttributeError):
        return False
    return "jarvis/sys/speak" in str(command)


if __name__ == "__main__":
    try:
        if "--block-speak" in sys.argv and is_speak_command(sys.stdin.read()):
            print(BLOCK_MESSAGE, file=sys.stderr)
            sys.exit(2)
    except Exception:
        pass
