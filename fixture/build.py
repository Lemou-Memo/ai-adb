"""Build and verify two optional Android probes using one temporary key."""
import os
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from bridge.build import Toolchain, output_options, publish


def build_probe(tools, lane, env):
    work = tools.work
    for src in ("ProbeActivity.java", "AndroidManifest.xml"):
        template = (HERE / src).read_text("utf8")
        text = template.replace("_lane_", lane).replace("_LANE_", lane.upper())
        (work / src).write_text(text, "utf8", newline="\n")

    (work / lane).mkdir()
    tools.dex("ProbeActivity.java", lane)
    raw, aligned, name = lane + "-raw.apk", lane + "-aligned.apk", lane + ".apk"
    tools.run("aapt2", "link", "-I", "android.jar", "--manifest", "AndroidManifest.xml",
              "-o", raw)
    with zipfile.ZipFile(work / raw, "a") as apk:
        entry = zipfile.ZipInfo("classes.dex")
        apk.writestr(entry, (work / lane / "classes.dex").read_bytes(), zipfile.ZIP_DEFLATED)
    tools.run("zipalign", "4", raw, aligned)
    signer = ["java", "-jar", "apksigner.jar"]
    tools.run(*signer, "sign", "--ks", "local.p12", "--ks-pass", "env:PROBE_PASSWORD",
              "--v4-signing-enabled", "false", "--out", name, aligned, env=env)
    tools.run(*signer, "verify", name)
    tools.run("zipalign", "-c", "4", name)
    package = "dev.local.aiadb.fixture." + lane
    info = tools.run("aapt", "dump", "badging", name).decode("utf8")
    if ("launchable-activity: name='" + package + ".ProbeActivity'") not in info or "uses-permission" in info:
        raise ValueError("Unexpected activity or permissions in " + name)
    print(package + "/.ProbeActivity verified")


def main():
    args = output_options(HERE, ["a.apk", "b.apk"])
    env = dict(os.environ, PROBE_PASSWORD=secrets.token_hex(24))
    with tempfile.TemporaryDirectory(prefix="ai-adb-fixture-") as tmp:
        work = Path(tmp)
        tools = Toolchain(work)
        shutil.copyfile(tools.tools / "lib/apksigner.jar", work / "apksigner.jar")
        tools.run("keytool", "-genkeypair", "-keystore", "local.p12", "-storetype", "PKCS12",
                  "-keyalg", "RSA", "-keysize", "2048", "-alias", "fixture", "-validity", "365",
                  "-dname", "CN=Temporary Fixture", "-storepass:env", "PROBE_PASSWORD",
                  "-keypass:env", "PROBE_PASSWORD", env=env)
        for lane in ("a", "b"):
            build_probe(tools, lane, env)
        for lane in ("a", "b"):
            publish(work, args, lane + ".apk")


if __name__ == "__main__":
    main()
