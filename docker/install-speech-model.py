"""Install a checked, local Whisper model into the TimeTracker model volume."""
import argparse
import hashlib
import os
from pathlib import Path
import tempfile

NAME = "ggml-small-q5_1.bin"
SHA256 = "ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb"


def install(source, directory):
    directory.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with source.open("rb") as reader, tempfile.NamedTemporaryFile(dir=directory, delete=False) as writer:
            temporary = Path(writer.name)
            digest = hashlib.sha256()
            for block in iter(lambda: reader.read(1 << 20), b""):
                digest.update(block)
                writer.write(block)
        if digest.hexdigest() != SHA256:
            raise ValueError("Model file does not match the pinned SHA-256 digest")
        temporary.chmod(0o644)
        os.replace(temporary, directory / NAME)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("directory", type=Path)
    options = parser.parse_args()
    install(options.source, options.directory)
    print("Installed verified " + NAME)
