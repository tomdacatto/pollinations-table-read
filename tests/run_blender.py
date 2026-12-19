import argparse
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def tee(command, log_path, env):
    with open(log_path, "w", encoding="utf-8", newline="\n") as log:
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", env=env,
        )
        output = []
        for line in process.stdout:
            print(line, end="")
            log.write(line)
            output.append(line)
        return process.wait(), output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--blender", required=True)
    parser.add_argument("--profile", default=tempfile.mkdtemp(prefix="table-read-profile-"))
    parser.add_argument("--log-dir")
    args = parser.parse_args()

    blender = str(Path(args.blender))
    profile = Path(args.profile)
    log_dir = Path(args.log_dir) if args.log_dir else profile
    build = Path(tempfile.mkdtemp(prefix="table-read-build-"))
    profile.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, BLENDER_USER_RESOURCES=str(profile))

    code, out = tee([blender, "-b", "--factory-startup", "--command", "extension", "build",
                     "--source-dir", str(ROOT), "--output-dir", str(build)], log_dir / "build.log", env)
    if code:
        return code
    zips = list(build.glob("*.zip"))
    if len(zips) != 1:
        print("expected exactly one built zip")
        return 1
    names = set(zipfile.ZipFile(zips[0]).namelist())
    if names != {"blender_manifest.toml", "__init__.py", "core.py", "LICENSE", "README.md"}:
        print("unexpected zip contents: " + repr(sorted(names)))
        return 1
    code, out = tee([blender, "-b", "--factory-startup", "--command", "extension", "install-file",
                     "-r", "user_default", "-e", str(zips[0])], log_dir / "install.log", env)
    if code:
        return code

    failures = 0
    for mode, flag in (("online", "--online-mode"), ("offline", "--offline-mode")):
        workdir = profile / ("work-" + mode)
        command = [blender, "-b", "--factory-startup", flag, "--python-exit-code", "1",
                   "--python", str(ROOT / "tests" / "blender_smoke.py"), "--", str(workdir)]
        code, out = tee(command, log_dir / ("smoke-" + mode + ".log"), env)
        summary = next((line.strip() for line in reversed(out) if line.startswith("SMOKE ")), "SMOKE summary missing")
        print(mode + ": " + summary)
        if code or not summary.startswith("SMOKE OK"):
            failures += 1
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
