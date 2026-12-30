"""Populate the shared Paddle model volume before the CPU worker starts."""

import argparse
import hashlib
import json
import re
import sys
import tempfile
import time
import urllib.request
from http.client import HTTPException
from pathlib import Path


MANIFEST = Path(__file__).resolve().parents[1] / "pdf_ocr_module/ocr_service/models/manifest.json"
CHUNK = 1024 * 1024


def checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while data := stream.read(CHUNK):
            digest.update(data)
    return digest.hexdigest()


def download(target: Path, url: str, expected: str) -> None:
    # Keep the old file intact until a verified replacement is on the same volume.
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False) as output:
        partial = Path(output.name)
    try:
        with urllib.request.urlopen(url, timeout=60) as response, partial.open("wb") as output:
            if not response.geturl().startswith("https://"):
                raise ValueError("Model download redirected outside HTTPS")
            while data := response.read(CHUNK):
                output.write(data)
        if checksum(partial) != expected:
            raise ValueError(f"Downloaded SHA-256 mismatch for {target.name}")
        partial.chmod(0o644)  # The worker can run under a different UID.
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def prepare(manifest: Path, dest: Path, check_only: bool) -> None:
    models = json.loads(manifest.read_text(encoding="utf-8"))
    if not check_only:
        dest.mkdir(parents=True, exist_ok=True)
    for name in ("detector", "recognizer"):
        model = models[name]
        filename, url, expected = model["file"], model["url"], model["sha256"]
        if (not re.fullmatch(r"[A-Za-z0-9_-]+\.pdparams", filename)
                or not re.fullmatch(r"[a-f0-9]{64}", expected)
                or not url.startswith("https://")):
            raise ValueError(f"Invalid manifest entry for {name}")
        target = dest / filename
        if target.is_symlink():
            raise ValueError(f"Refusing symlink at {target}")
        if target.is_file() and checksum(target) == expected:
            print(f"Verified cached {filename}", flush=True)
            continue
        if check_only:
            raise ValueError(f"Missing model or SHA-256 mismatch at {target}")
        for attempt in range(1, 4):
            print(f"Downloading {filename} (attempt {attempt}/3)", flush=True)
            try:
                download(target, url, expected)
                break
            except (OSError, HTTPException) as error:
                if attempt == 3:
                    raise
                print(f"Retrying after {error}", file=sys.stderr, flush=True)
                time.sleep(2 ** attempt)
        print(f"Verified and installed {filename}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--dest", type=Path, default=Path("/models"))
    parser.add_argument("--check-only", action="store_true", help="Never download or modify files")
    args = parser.parse_args()
    try:
        prepare(args.manifest, args.dest, args.check_only)
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as exc:
        sys.exit(f"Model preparation failed: {exc}")
