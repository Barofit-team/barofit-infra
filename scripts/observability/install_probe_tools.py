#!/usr/bin/env python3
"""Install official pinned tools after checking the published SHA256 manifest."""
import argparse
import hashlib
import io
import pathlib
import platform
import tarfile
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    system = "darwin" if platform.system() == "Darwin" else "linux"
    arch = "arm64" if platform.machine() in ["arm64", "aarch64"] else "amd64"
    for repository, version, executable in [
        ("blackbox_exporter", "0.30.0", "blackbox_exporter"),
        ("prometheus", "3.16.0", "promtool"),
    ]:
        base = (
            f"https://github.com/prometheus/{repository}/releases/download/v{version}/"
        )
        filename = f"{repository}-{version}.{system}-{arch}.tar.gz"
        with urllib.request.urlopen(base + "sha256sums.txt", timeout=60) as response:
            checks = {
                line.split()[1].lstrip("*"): line.split()[0]
                for line in response.read().decode().splitlines()
            }
        with urllib.request.urlopen(base + filename, timeout=120) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != checks[filename]:
            raise RuntimeError("Checksum mismatch: " + filename)
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            member = next(
                member
                for member in archive.getmembers()
                if member.isfile() and member.name.endswith("/" + executable)
            )
            target = args.output / executable
            target.write_bytes(archive.extractfile(member).read())
            target.chmod(0o755)
        print(executable + " " + version + " checksum verified")


if __name__ == "__main__":
    main()
