# Build from source

Run the commands below from the repository root. The scripts use local tools, work offline, and never contact a device. Only the display bridge is needed for real sessions.

## Prerequisites

| Tool | Selection |
| --- | --- |
| Python 3.10+ | Use `python` or the equivalent Python 3 executable on your system. The builds use the standard library. |
| JDK 17+ | Set `AI_ADB_JDK` to the JDK root to override `JAVA_HOME`. When both are unset the scripts look for `javac` on `PATH`. |
| Android SDK | Install **Android SDK Platform 35** and **Android SDK Build-Tools 35.0.0** locally. Set `ANDROID_HOME` to the SDK root. The fallback is `ANDROID_SDK_ROOT`, then the platform's default SDK directory. |

The JDK root contains `bin/javac`. The SDK root contains `platforms/android-35/android.jar` and `build-tools/35.0.0/lib/d8.jar`. The scripts copy Java sources and their dependencies into temporary directories and pass relative paths to Java tools. This also works from Windows checkouts with spaces or Chinese characters in their paths.

## Display bridge

```sh
python -B bridge/build.py --out-dir build/check
```

This compiles [AiScreen.java](../bridge/AiScreen.java), runs D8 with minimum API 30, verifies the DEX archive and writes `build/check/ai-screen.jar`. Compare it with the included `bridge/ai-screen.jar` used by the host. To deliberately replace the bundled file, run `python -B bridge/build.py --force`. The minimum DEX API level alone cannot establish compatibility with the device's display services.

## Optional test apps

```sh
python -B fixture/build.py
```

The script builds two launchers from [ProbeActivity.java](../fixture/ProbeActivity.java) and [AndroidManifest.xml](../fixture/AndroidManifest.xml). They display the Android display ID, tap and swipe counters, and the last finger-up coordinates. The build checks the launcher, absence of requested permissions, alignment, and APK signature.

| Output | Activity |
| --- | --- |
| `fixture/a.apk` | `dev.local.aiadb.fixture.a/.ProbeActivity` |
| `fixture/b.apk` | `dev.local.aiadb.fixture.b/.ProbeActivity` |

Each run signs both APKs with a new test key and discards it when the temporary directory closes. Keep the original signed pair if you need the same signatures. Android will reject an in-place update signed by a different key.

## Check a rebuild

Both scripts print SHA-256 hashes and refuse to replace existing files by default. To preserve existing artifacts, build into a fresh location. Use `--force` only when you intend to replace the named outputs.

```sh
python -B bridge/build.py --out-dir build/check
python -B fixture/build.py --out-dir build/check
```

For repeatability, use the same source revision, JDK build, SDK packages and host. The [CI workflow](../.github/workflows/ci.yml) builds twice on Linux and compares the entire JAR. For each APK it compares `classes.dex`, `AndroidManifest.xml` and `resources.arsc`. The temporary signing key changes the APK hashes.

## Offline tests

```sh
python -B -m unittest discover -s tests -v
python -B simulate.py
```

Both commands run on Windows and Linux in CI. For the optional recording tests, provide Pillow, FFmpeg with libx264, and ffprobe. The simulation checks host behavior without an Android device. Actual app placement, touch routing and OEM display policies require separate hardware tests.
