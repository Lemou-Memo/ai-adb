---
name: ai-adb
description: Coordinate live Android devices across Codex sessions. Use for 本机 ADB 真机调试、平板自动排队、虚拟屏并行测试, native adb commands, scripts or Android MCP tools. Offline log analysis needs no reservation.
---

# Schedule Android work

Use the installed `ai_adb.py` under `$CODEX_HOME/ai-adb`. If `CODEX_HOME` is unset, use `~/.codex/ai-adb`. Use the absolute script path in every call. In the examples `CLI` means `python -B "/absolute/path/to/ai-adb/ai_adb.py"`. Use the local Python 3.10+ executable.

1. Confirm the task authorizes operations on the target device. Run `CLI devices` and `CLI -s SERIAL status` before any live-device work, including a script or an MCP session. Verify the serial after every reconnect.
2. Use the scheduler automatically, even when status looks idle. A status check alone does not reserve anything. Wait in the queue for a busy device. If waiting times out, recheck status and retry within the task's time budget or work offline. Never switch to raw ADB to avoid the queue.
3. Keep one owner identity for the whole operation. Codex normally provides `CODEX_THREAD_ID`. If missing, choose a unique label and put `--owner LABEL` before the subcommand on every call. Only reuse or close a reservation you own.

## Native screen, system tests and scripts

- Single command, for example `CLI -s SERIAL run -- shell wm size`. Omit the adb executable and serial after `--`. This queues for exclusive access and releases it automatically when the command ends.
- Whole script, for example `CLI -s SERIAL exec -- python test.py`. Verify that the script targets this serial and keeps its processes within the reservation.
- For a sequence of commands, a live MCP tool, performance tests, rotation, keyboard or system UI, reserve the whole device with `CLI -s SERIAL X open --wait 120`. Check success before proceeding. Keep the same owner and use `run` for ADB commands under X. Keep X alive with `X keep` before the idle deadline. Restore temporary changes, stop captures and release your own X in a finally block with `CLI -s SERIAL X close`. Verify `status`.

## Shared virtual screens

Use only when shared or virtual-display testing is explicitly intended. The default limit is four slots, configurable from one to six. The scheduler may delay new screens when the device is busy. Do not weaken resource limits just to admit another screen.

- Run `CLI -s SERIAL auto open PACKAGE --wait 120`. Retain the returned slot, check `status` for `mine` and `ready`, and verify the display ID is positive. Never guess a display ID, move an existing task without authorization or fall back to the main screen.
- Use `CLI -s SERIAL SLOT screenshot before.png` to choose coordinates. Use the same slot for `tap X Y`, `swipe X1 Y1 X2 Y2 --ms 350`, `back` or `launch`. Confirm the result with another screenshot. A sent command does not prove the app reacted.
- For recording, use `record clip.mp4 --seconds 60 --fps 8` and `stop-record` on that slot. Use fresh file names. Check exit codes and JSON results for scheduling and screen commands.
- If focus or app identity changes, stop input and inspect the slot. A virtual screen still shares app data, hardware and some focus with other users. Close your shared slot before requesting exclusive access.
- On all exits, stop your recording, save work and run `CLI -s SERIAL SLOT close` for each slot acquired here, then check `status`. Closing destroys that screen's activities.

These reservations coordinate participating sessions on this computer. Hardware touches, other hosts and clients outside the scheduler can still interfere. The optional Bash hook only checks recognizable direct adb commands. It cannot reserve devices for scripts or MCP on its own.
