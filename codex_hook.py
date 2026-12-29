"""Optional Codex PreToolUse guard for accidental direct adb invocations.

Only inspect the supplied Bash command. No process execution, file inspection
or approval decisions for other tools. This is a syntax heuristic, not an
access-control boundary. Aliases, nested interpreters, constructed commands
and complex shell quoting may evade it or be misclassified.
"""

import json
from pathlib import Path
import re
import shlex
import sys


_BREAKS = ";&|(){}\n"
_HERE_DOC = re.compile(
    r"""<<-?\s*(['"]?)([A-Za-z_]\w*)\1[ \t]*\n.*?^\t*\2[ \t]*$""", re.M | re.S
)
_HERE_STRING = re.compile(r"""@(['"])[ \t]*\n.*?^\1@""", re.M | re.S)


def _direct(words):
    # Recognize simple env assignments and common program launchers only.
    i = 0
    while i < len(words) and (re.match(r"^[a-z_]\w*=", words[i])
                              or words[i] in {"command", "env", "sudo", "exec", "then", "do"}):
        i += 1
    if words[i:i + 1] == ["start-process"]:
        i += 1
        if words[i:i + 1] == ["-filepath"]:
            i += 1
    return i < len(words) and bool(re.search(r"(?:^|[/\\])adb(?:\.exe)?$", words[i]))


def direct_adb(command):
    # Non-POSIX tokenization preserves Windows path separators. Quoted text
    # stays a single token, including common PowerShell here-strings.
    text = _HERE_STRING.sub(" ", _HERE_DOC.sub(" ", command.replace("\r\n", "\n")))
    lexer = shlex.shlex(text, posix=False, punctuation_chars=_BREAKS)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    words = []
    comment = False
    try:
        for token in lexer:
            if token.startswith("#"):
                comment = True
            if comment and "\n" not in token:
                continue
            if all(char in _BREAKS for char in token):
                if _direct(words):
                    return True
                words = []
                comment = False
            else:
                words.append(token.strip("\"'").lower())
    except ValueError:
        # Do not block an unrelated command just because parsing was ambiguous.
        pass
    return _direct(words)


def decision(event):
    """Return only an explicit denial or None to defer to Codex."""
    if not isinstance(event, dict) or event.get("hook_event_name") != "PreToolUse":
        return None
    if event.get("tool_name") != "Bash":
        return None
    data = event.get("tool_input")
    command = data.get("command") if isinstance(data, dict) else None
    if not isinstance(command, str) or not direct_adb(command):
        return None
    script = Path(__file__).absolute().with_name("ai_adb.py")
    reason = (
        f'Direct adb can disrupt another session. Discover devices with python "{script}" devices. '
        "For commands that target a device, use "
        f'python "{script}" -s SERIAL run -- shell ... for a single command. '
        "For a sequence, reserve X, use exec, then close X. "
        "Replace SERIAL with the target device and respect active reservations."
    )
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}


def main():
    try:
        event = json.loads(sys.stdin.buffer.read())
    except (ValueError, UnicodeError):
        return
    response = decision(event)
    if response:
        print(json.dumps(response))


if __name__ == "__main__":
    main()
