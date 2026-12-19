"""Fetch and verify the pinned CPython runtime and GNU RISC-V tools for CI."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

HOSTS = {
    "linux-x86_64": ("x86_64-unknown-linux-gnu", "linux-x64"),
    "macos-arm64": ("aarch64-apple-darwin", "darwin-arm64"),
    "macos-x86_64": ("x86_64-apple-darwin", "darwin-x64"),
}


def fetch(folder, suffix):
    assets = json.loads(Path(__file__).with_name("downloads.json").read_text())
    name, = [key for key in assets if key.endswith(suffix)]
    path = folder / name
    if not path.is_file():
        subprocess.run(["curl", "-fsSL", "--retry", "4", "--output", path,
                        assets[name]["url"]], check=True)
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != assets[name]["sha256"]:
            raise SystemExit(f"Checksum mismatch for {name}")
    print(f"Verified {name}")
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("platform", choices=HOSTS)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    python, xpack = HOSTS[args.platform]
    fetch(args.folder, python + "-install_only_stripped.tar.gz")
    archive = fetch(args.folder, xpack + ".tar.gz")
    tools = args.folder / "xpack"
    tools.mkdir()
    subprocess.run(["tar", "-xzf", archive, "--strip-components=1", "-C", tools], check=True)
