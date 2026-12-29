# AI ADB

Schedule Android work across local Codex sessions. Give each compatible app its own virtual display, or reserve the physical device for a whole script. New requests wait in order. Current holders can continue their work and release the device.

## Install with Codex

> Install https://github.com/Lemou-Memo/ai-adb following INSTALL.md. Enable global scheduling and the direct-command check. Run the offline tests and verify installation without touching a real device.

Requires Python 3.10+ and Git. Review the source before installation. For a manual installation, run these commands in a fresh checkout.

```sh
python -B -m unittest discover -s tests -v
python -B simulate.py
python -B install.py --hook
```

The installer puts the tool and skill under CODEX_HOME (default `~/.codex`), adds a marked section to global instructions, and backs up changed files. Omit `--hook` to skip the optional direct-command check. Start a fresh session. Review the command with `/hooks` in a supported Codex CLI. Untrusted hooks are skipped. The installer never changes trust settings, overwrites adb, or changes your PATH. To remove an installation, use `python -B install.py --uninstall`.

## Examples

Real devices require Android Platform Tools on PATH. Replace SERIAL and the package name. The examples use the checkout. The installed CLI is under `$CODEX_HOME/ai-adb/ai_adb.py`. Codex supplies the thread identity. Outside Codex give each caller its own owner label.

```sh
python ai_adb.py devices
python ai_adb.py -s SERIAL status
python ai_adb.py -s SERIAL run -- shell wm size
python ai_adb.py -s SERIAL exec --wait 300 -- python test.py
python ai_adb.py -s SERIAL --owner alice auto open org.example.app
```

Use the returned slot in place of A. Check screenshots before sending input. Close every slot you acquired, including after errors.

```sh
python ai_adb.py -s SERIAL --owner alice A screenshot before.png
python ai_adb.py -s SERIAL --owner alice A tap 400 300
python ai_adb.py -s SERIAL --owner alice A screenshot after.png
python ai_adb.py -s SERIAL --owner alice A close
```

Use `X open` before multi-step, performance or system UI tests and `X close` in a finally block. The owner can call `run` or `exec` within X. Run scripts synchronously and check that they honor ANDROID_SERIAL. Detached children can outlive their reservation. Use `keep` for long idle periods. Default queue timeout is 120 seconds, idle expiry 1200 seconds. Closing a display destroys its activities.

Use `monitor` to inspect load. On an idle device use `--owner admin configure --max-slots 2` for a conservative start. The default ceiling is four, configurable from one to six. New displays wait at 85% CPU, 90% GPU, thermal status 3, or below 768 MiB available memory. Unavailable signals are null. Missing memory data or missing both CPU and thermal status limits new admissions to two. These defaults are heuristics.

The scheduler is cooperative and local to one OS user. It cannot control unrelated ADB clients, hardware input, other hosts or arbitrary code in scripts. The optional hook detects common shell commands and can miss aliases or nested interpreters. Virtual displays share resources and sometimes focus, and availability varies by Android build. No permanent APK is required. Recording requires FFmpeg with libx264. The simulation checks routing and scheduling with synthetic frames, not real device performance. Keep local state, logs and recordings private.

[Build from source](build.md) · [MIT](../LICENSE)
