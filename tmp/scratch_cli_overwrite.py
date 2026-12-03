from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from conftest import mock_wheel  # noqa: E402


def main(tmp):
    base = Path(tmp)
    base.mkdir(parents=True, exist_ok=True)
    wheel = mock_wheel(base, "fancy")
    dest = base / "dest"

    env = dict(__import__("os").environ)
    code = (
        "import sys; from installer.__main__ import _main;"
        "_main(sys.argv[1:], 'python -m installer')"
    )
    args = [
        sys.executable,
        "-c",
        code,
        str(wheel),
        "-d",
        str(dest),
        "--no-compile-bytecode",
    ]
    subprocess.run(args, check=True, env=env)
    target = next(dest.rglob("fancy/__init__.py"))
    target.write_text("PRE-EXISTING CONTENT")

    # Second install without overwrite must fail.
    strict = subprocess.run(args, env=env, capture_output=True, text=True)
    assert strict.returncode != 0
    assert "File already exists" in strict.stderr
    assert target.read_text() == "PRE-EXISTING CONTENT"

    # With --overwrite-existing it must succeed and replace the file.
    lax = subprocess.run(args + ["--overwrite-existing"], env=env, check=True)
    assert target.read_text() != "PRE-EXISTING CONTENT"
    print("CLI overwrite_existing behaviour preserved")


if __name__ == "__main__":
    main(sys.argv[1])
