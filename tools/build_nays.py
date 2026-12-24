"""Build the experimental Nays2DH CPU solver in a separate native environment."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

from build_landlab import checkout, run

SOURCES = (
    (
        "iriclib", "https://github.com/i-RIC/iriclib_v4.git", "v4.0.58",
        "4f9a7d8ba324604819c02fa2408aed312483af96",
    ),
    (
        "nays2dh", "https://github.com/iRICsolvers/v4_Nays2DH.git", None,
        "0cc4087c427b8df6a8aa70b528bb1fa47248ea5a",
    ),
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    for tool in ("git", "cmake", "ninja"):
        if shutil.which(tool) is None:
            parser.error(f"Required build tool not on PATH: {tool}")
    compiler = shutil.which("gfortran")
    if compiler is None:
        parser.error("Required build tool not on PATH: gfortran")
    if sys.platform == "win32" and shutil.which("cl") is None:
        parser.error("Use an x64 Visual Studio developer shell with the Nays environment")

    tools = Path(__file__).resolve().parent
    root = tools.parent / ".build-tools"
    sources = {
        name: checkout(root, name, url, tag, revision)
        for name, url, tag, revision in SOURCES
    }
    prefix = root / "nays-install"
    environment = Path(sys.prefix)
    dependency_prefix = environment / "Library" if sys.platform == "win32" else environment
    common = [
        "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
        f"-DCMAKE_INSTALL_PREFIX={prefix}",
        "-DCMAKE_INSTALL_MESSAGE=LAZY",
    ]
    sdk_build = root / "nays-sdk-portable-build"
    run(
        "cmake", "-S", str(tools / "nays" / "sdk"), "-B", str(sdk_build),
        *common, f"-DCMAKE_PREFIX_PATH={dependency_prefix}",
        f"-DPython_ROOT_DIR={environment}", f"-DPython_EXECUTABLE={sys.executable}",
        f"-DIRICLIB_SOURCE={sources['iriclib']}",
    )
    run("cmake", "--build", str(sdk_build), "--parallel", str(args.jobs))
    run("cmake", "--install", str(sdk_build))
    solver_build = root / "nays-portable-build"
    run(
        "cmake", "-S", str(tools / "nays"), "-B", str(solver_build),
        *common, f"-DCMAKE_PREFIX_PATH={dependency_prefix};{prefix}",
        "-DCMAKE_Fortran_COMPILER=gfortran",
        f"-DNAYS2DH_SOURCE={sources['nays2dh']}",
    )
    run("cmake", "--build", str(solver_build), "--parallel", str(args.jobs))
    run("cmake", "--install", str(solver_build))
    (prefix / "build.json").write_text(
        json.dumps({
            "sources": {name: revision for name, _, _, revision in SOURCES},
            "fortran": subprocess.check_output(
                [compiler, "--version"], text=True,
            ).splitlines()[0],
            "fortran_bin": str(Path(compiler).resolve().parent),
            "audit_sources_sha256": {
                name: hashlib.sha256((tools / "nays" / name).read_bytes()).hexdigest()
                for name in ("audit.f90", "CMakeLists.txt")
            },
            "python": sys.version,
            "validation_status": "build_only",
        }, indent=2) + "\n", encoding="utf-8",
    )
    print(f"Experimental solver installed in {prefix / 'bin'}; physics is not qualified.")


if __name__ == "__main__":
    main()
