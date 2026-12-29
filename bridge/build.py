"""Build the Android display bridge offline. Shared helpers also build the probes."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
EXE = ".exe" if os.name == "nt" else ""


def output_options(directory, names):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=directory,
                        help="output directory (default: script directory)")
    parser.add_argument("--force", action="store_true", help="replace existing build outputs")
    args = parser.parse_args()
    args.out_dir = args.out_dir.resolve()
    for name in names:
        path = args.out_dir / name
        if path.is_symlink():
            parser.error(f"refusing to write through symlink {path}")
        if path.exists() and not args.force:
            parser.error(f"{path} exists. Use --out-dir for a fresh build or --force to replace.")
    return args


def publish(work, args, name):
    args.out_dir.mkdir(parents=True, exist_ok=True)
    data = (work / name).read_bytes()
    with (args.out_dir / name).open("wb" if args.force else "xb") as out:
        out.write(data)
    print(hashlib.sha256(data).hexdigest(), name)


def sdk_path():
    specified = os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT")
    if specified:
        return Path(specified).expanduser().resolve()
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk"
    if sys.platform == "darwin":
        return Path.home() / "Library/Android/sdk"
    return Path.home() / "Android/Sdk"


def jdk_bin():
    specified = os.getenv("AI_ADB_JDK") or os.getenv("JAVA_HOME")
    if specified:
        folder = Path(specified).expanduser().resolve() / "bin"
    elif shutil.which("javac"):
        folder = Path(shutil.which("javac")).resolve().parent
    else:
        raise SystemExit("Set AI_ADB_JDK to a local JDK 17+ directory.")
    javac = folder / ("javac" + EXE)
    if not javac.is_file():
        raise SystemExit(f"Missing {javac}. Set AI_ADB_JDK to a local JDK 17+ directory.")
    version = subprocess.check_output([javac, "-version"], stderr=subprocess.STDOUT)
    match = re.search(rb"javac\s+(\d+)", version)
    if not match or int(match[1]) < 17:
        raise SystemExit("JDK 17+ required. Set AI_ADB_JDK to override JAVA_HOME.")
    return folder


class Toolchain:
    def __init__(self, work):
        self.work = work
        self.jdk = jdk_bin()
        sdk = sdk_path()
        self.tools = sdk / "build-tools/35.0.0"
        # Keep source names and all Java arguments relative, including on Windows.
        for path in (sdk / "platforms/android-35/android.jar", self.tools / "lib/d8.jar"):
            if not path.is_file():
                raise SystemExit(f"Missing {path}. Check ANDROID_HOME, SDK 35 and Build Tools 35.0.0.")
            shutil.copyfile(path, work / path.name)

    def run(self, tool, *args, env=None):
        folder = self.jdk if tool in ("javac", "java", "keytool") else self.tools
        exe = folder / (tool + EXE)
        if not exe.is_file():
            raise SystemExit(f"Missing tool: {exe}")
        return subprocess.run([exe, *args], cwd=self.work, check=True, env=env,
                              stdout=subprocess.PIPE).stdout

    def dex(self, source, output):
        classes = Path(output).stem + "-classes"
        (self.work / classes).mkdir()
        self.run("javac", "--release", "8", "-encoding", "UTF-8", "-cp", "android.jar",
                 "-d", classes, source)
        files = sorted(p.relative_to(self.work) for p in (self.work / classes).rglob("*.class"))
        self.run("java", "-cp", "d8.jar", "com.android.tools.r8.D8", "--min-api", "30",
                 "--lib", "android.jar", "--output", output, *files)


def main():
    name = "ai-screen.jar"
    args = output_options(HERE, [name])
    with tempfile.TemporaryDirectory(prefix="ai-adb-bridge-") as tmp:
        work = Path(tmp)
        tools = Toolchain(work)
        shutil.copyfile(HERE / "AiScreen.java", work / "AiScreen.java")
        tools.dex("AiScreen.java", name)
        with zipfile.ZipFile(work / name) as jar:
            if jar.namelist() != ["classes.dex"] or not jar.read("classes.dex").startswith(b"dex\n"):
                raise ValueError("Invalid display bridge archive")
        publish(work, args, name)


if __name__ == "__main__":
    main()
