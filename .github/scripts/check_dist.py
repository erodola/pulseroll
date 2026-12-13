"""Validate built wheel and sdist artifacts before shipping.

Usage, from the repository root, after ``python -m build``::

    python .github/scripts/check_dist.py dist [--typecheck]

Checks that both wheel and sdist carry ``pulseroll/py.typed`` and match the
version in ``pyproject.toml``, then installs the wheel into an isolated virtual
environment, imports it with ``python -I``, runs ``tests/typing_smoke.py``, and
optionally type-checks ``tests/typing_smoke.py`` against the installed wheel.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import venv
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MYPY = "mypy==2.4.1"


def project_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    if sys.version_info >= (3, 11):
        import tomllib

        version = tomllib.loads(text).get("project", {}).get("version")
    else:
        project = re.search(r"^\[project\]\s*$(.*?)(?=^\[|\Z)", text, re.MULTILINE | re.DOTALL)
        match = re.search(r'^version\s*=\s*"([^"]+)"', project.group(1) if project else "", re.MULTILINE)
        version = match.group(1) if match else None
    if not isinstance(version, str):
        sys.exit("check_dist: no [project] version in pyproject.toml")
    return version


def only(dist: Path, pattern: str) -> Path:
    found = sorted(dist.glob(pattern))
    if len(found) != 1:
        sys.exit(f"check_dist: expected one {pattern} in {dist}, found {[p.name for p in found]}")
    return found[0]


def run(*args: str | Path, cwd: Path, env: dict[str, str] | None = None) -> None:
    print("+", " ".join(str(a) for a in args), flush=True)
    subprocess.run([str(a) for a in args], cwd=cwd, env=env, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else "")
    parser.add_argument("dist", type=Path, help="the folder python -m build wrote to")
    parser.add_argument("--typecheck", action="store_true", help=f"also type-check tests/typing_smoke.py ({MYPY})")
    options = parser.parse_args()
    dist = options.dist.resolve()
    version = project_version()

    wheel, sdist = only(dist, "pulseroll-*.whl"), only(dist, "pulseroll-*.tar.gz")
    if not wheel.name.startswith(f"pulseroll-{version}-") or sdist.name != f"pulseroll-{version}.tar.gz":
        sys.exit(f"check_dist: {wheel.name} and {sdist.name} are not both version {version} (pyproject.toml)")
    with zipfile.ZipFile(wheel) as zf:
        wheel_names = zf.namelist()
        if "pulseroll/py.typed" not in wheel_names:
            sys.exit(f"check_dist: {wheel.name} has no pulseroll/py.typed")
        license_in_wheel = any(
            n.endswith("/LICENSE") and f"pulseroll-{version}.dist-info/" in n for n in wheel_names
        )
        if not license_in_wheel:
            sys.exit(f"check_dist: {wheel.name} has no LICENSE in dist-info")
        meta_path = f"pulseroll-{version}.dist-info/METADATA"
        if meta_path not in wheel_names:
            sys.exit(f"check_dist: {wheel.name} has no {meta_path}")
        meta_text = zf.read(meta_path).decode("utf-8")
        mandatory_deps = [
            line
            for line in meta_text.splitlines()
            if line.startswith("Requires-Dist:") and "; extra ==" not in line
        ]
        if mandatory_deps:
            sys.exit(
                f"check_dist: {wheel.name} declares mandatory runtime dependencies: {mandatory_deps}"
            )
    with tarfile.open(sdist) as tf:
        sdist_names = tf.getnames()
        if f"pulseroll-{version}/src/pulseroll/py.typed" not in sdist_names:
            sys.exit(f"check_dist: {sdist.name} has no src/pulseroll/py.typed")
        if f"pulseroll-{version}/LICENSE" not in sdist_names:
            sys.exit(f"check_dist: {sdist.name} has no LICENSE")
    print(f"py.typed, LICENSE, and zero mandatory deps verified in {wheel.name} and {sdist.name}")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        env_dir = Path(tmp) / "venv"
        venv.EnvBuilder(with_pip=True, symlinks=os.name != "nt").create(env_dir)
        python = env_dir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        run(python, "-m", "pip", "install", "-q", "--no-index", wheel, cwd=Path(tmp))
        check = (
            "import importlib.resources, pathlib, sys, pulseroll\n"
            "where = pathlib.Path(pulseroll.__file__).resolve()\n"
            "assert pathlib.Path(sys.prefix).resolve() in where.parents, f'pulseroll imported from {where}'\n"
            "assert importlib.resources.files('pulseroll').joinpath('py.typed').is_file(), 'no py.typed installed'\n"
            f"assert pulseroll.__version__ == {version!r}, pulseroll.__version__\n"
            "print('installed', pulseroll.__version__, 'at', where.parent)\n"
        )
        run(python, "-I", "-c", check, cwd=Path(tmp))
        run(python, "-I", ROOT / "tests" / "typing_smoke.py", cwd=Path(tmp))
        if options.typecheck:
            run(python, "-m", "pip", "install", "-q", MYPY, cwd=Path(tmp))
            clean = {k: v for k, v in os.environ.items() if k != "MYPYPATH"}
            run(
                python,
                "-m",
                "mypy",
                "--config-file",
                ROOT / "pyproject.toml",
                "--cache-dir",
                Path(tmp) / "mypy_cache",
                "--python-executable",
                python,
                ROOT / "tests" / "typing_smoke.py",
                cwd=Path(tmp),
                env=clean,
            )
    print("check_dist: ok")


if __name__ == "__main__":
    main()
