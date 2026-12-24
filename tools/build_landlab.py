"""Build pinned GitHub sources using an already provisioned Conda environment."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

SOURCES = (
    (
        "requireit",
        "https://github.com/mcflugen/requireit.git",
        "v0.12.0",
        "b55cd93ee29d08c5d70d63e9a810daf59fd161ad",
    ),
    (
        "py-richdem",
        "https://github.com/mcflugen/py-richdem.git",
        "v2.2.0rc3",
        "a725da5e6fb32fc7c6dc9cbd7387237fd01398ac",
    ),
    (
        "landlab",
        "https://github.com/landlab/landlab.git",
        "v2.12.0",
        "1cc25c777dc73c1fe83645f1f1c6356f82ff56d6",
    ),
    (
        "meanderpy",
        "https://github.com/zsylvester/meanderpy.git",
        "v0.2.0",
        "0b836b4896ced7e70aab6d81972d81bc72e86d57",
    ),
)


def run(*args: str, env: dict[str, str] | None = None) -> None:
    subprocess.run(args, check=True, env=env)


def checkout(root: Path, name: str, url: str, tag: str | None, revision: str) -> Path:
    source = root / "sources" / name
    if not source.exists():
        if tag is None:
            run("git", "init", str(source))
            run("git", "-C", str(source), "remote", "add", "origin", url)
            run("git", "-C", str(source), "fetch", "--depth", "1", "origin", revision)
            run("git", "-C", str(source), "switch", "--detach", "FETCH_HEAD")
        else:
            run("git", "clone", "--depth", "1", "--branch", tag, url, str(source))
    actual = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
    ).strip()
    if actual != revision:
        raise RuntimeError(f"{source}: expected revision {revision}, found {actual}")
    run("git", "-C", str(source), "diff", "--exit-code", "HEAD", "--")
    return source


def install(source: Path, env: dict[str, str]) -> None:
    run(
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-index",
        "--no-deps",
        "--no-build-isolation",
        str(source),
        env=env,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if sys.version_info[:2] != (3, 12):
        parser.error("Use the project's Python 3.12 environment")
    for tool in ("git", "cmake", "ninja"):
        if shutil.which(tool) is None:
            parser.error(f"Required build tool not on PATH: {tool}")
    if sys.platform == "win32" and shutil.which("cl") is None:
        parser.error("Run from an x64 Visual Studio developer shell with Conda activated")
    if sys.platform == "darwin" and not os.environ.get("OPENMP_PREFIX"):
        parser.error("Set OPENMP_PREFIX to an installed OpenMP runtime prefix")

    root = Path(__file__).resolve().parents[1] / ".build-tools"
    (root / "sources").mkdir(parents=True, exist_ok=True)
    sources = {
        name: checkout(root, name, url, tag, revision)
        for name, url, tag, revision in SOURCES
    }
    richdem = sources["py-richdem"]
    run("git", "-C", str(richdem), "submodule", "update", "--init", "vendor/richdem")
    prefix = root / "richdem-install"
    build = root / "richdem-build"
    configure = [
        "cmake",
        "-S",
        str(richdem / "vendor" / "cmake"),
        "-B",
        str(build),
        "-G",
        "Ninja",
        f"-DCMAKE_INSTALL_PREFIX={prefix}",
        "-DCMAKE_INSTALL_LIBDIR=lib",
        "-DCMAKE_BUILD_TYPE=Release",
    ]
    if sys.platform == "win32":
        configure.append("-DCMAKE_CXX_COMPILER=cl")
    run(*configure)
    run("cmake", "--build", str(build), "--parallel", str(args.jobs))
    run("cmake", "--install", str(build))

    env = os.environ.copy()
    env["RICHDEM_PREFIX"] = str(prefix)
    env["LANDLAB_BUILD_CPU_COUNT"] = str(args.jobs)
    env["LANDLAB_BUILD_RELEASE"] = "1"
    env["PIP_NO_INDEX"] = "1"
    for name in ("requireit", "py-richdem", "landlab", "meanderpy"):
        install(sources[name], env)
    run(sys.executable, "-m", "pip", "check")
    run(
        sys.executable,
        "-c",
        "import landlab; from landlab import RasterModelGrid; "
        "assert landlab.__version__ == '2.12.0'; "
        "print('Landlab', landlab.__version__); print(RasterModelGrid((3, 3)))",
    )


if __name__ == "__main__":
    main()
