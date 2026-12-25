"""Install pinned preview dependencies without changing project settings or existing files."""

import argparse
import hashlib
import io
import json
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath


def install(project: Path, downloads: Path | None = None) -> None:
    project = project.resolve()
    if not project.exists():
        # A standalone inspection project, so no game project has to be touched.
        project.mkdir(parents=True)
        (project / "project.godot").write_text(
            'config_version=5\n\n[application]\n\nconfig/name="TerrainWaterPreview"\n'
            'run/main_scene="res://TerrainWaterPreview/preview.tscn"\n',
            encoding="utf-8",
        )
    if not (project / "project.godot").is_file():
        raise ValueError(f"No project.godot in {project}")
    templates = Path(__file__).resolve().parents[1] / "godot"
    dependencies = json.loads((templates / "dependencies.json").read_text(encoding="utf-8"))
    targets = ("addons/m_terrain", "mterrain", "addons/waterways", "TerrainWaterPreview")
    for relative in targets:
        if (project / relative).exists():
            raise FileExistsError(f"Refusing to overwrite {project / relative}")
    with tempfile.TemporaryDirectory(prefix=".terrain-water-install-", dir=project) as temp:
        staging = Path(temp)
        for name, dependency in dependencies.items():
            archive_name = "mterrain-0.18.2.zip" if name == "m_terrain" else "waterways-cd4c633.zip"
            if downloads is None:
                with urllib.request.urlopen(dependency["url"], timeout=120) as response:
                    payload = response.read()
            else:
                payload = (downloads / archive_name).read_bytes()
            if hashlib.sha256(payload).hexdigest() != dependency["sha256"]:
                raise ValueError(f"Dependency checksum mismatch: {name}")
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                for member in archive.infolist():
                    if member.is_dir():
                        continue
                    relative = PurePosixPath(member.filename)
                    if name == "waterways":
                        relative = PurePosixPath(*relative.parts[1:])
                        if relative == PurePosixPath("LICENSE"):
                            relative = PurePosixPath("addons/waterways/LICENSE")
                        elif not relative.is_relative_to("addons/waterways"):
                            continue
                    elif not any(relative.is_relative_to(p) for p in targets[:2]):
                        continue
                    if relative.is_absolute() or ".." in relative.parts:
                        raise ValueError(f"Unsafe archive path: {member.filename}")
                    destination = staging / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(archive.read(member))
        river = staging / "addons" / "waterways" / "river_manager.gd"
        text = river.read_text(encoding="utf-8")
        for ending in (
            "\t\treturn _material.get_shader_parameter(param_name)",
            "\t\treturn DEFAULT_PARAMETERS[property]",
        ):
            if text.count(ending + "\n") != 1:
                raise ValueError("Pinned Waterways compatibility patch no longer applies")
            text = text.replace(ending + "\n", ending + "\n\treturn null\n", 1)
        river.write_text(text, encoding="utf-8")
        preview = staging / "TerrainWaterPreview"
        preview.mkdir()
        for name in ("preview.gd", "preview.tscn", "terrain.gdshader", "dependencies.json"):
            shutil.copyfile(templates / name, preview / name)
        for relative in targets:
            target = project / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            (staging / relative).rename(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument(
        "--downloads", type=Path, help="Directory with predownloaded pinned archives",
    )
    arguments = parser.parse_args()
    try:
        install(arguments.project, arguments.downloads)
    except (ValueError, OSError, zipfile.BadZipFile) as error:
        parser.exit(1, f"Preview installation failed: {error}\n")
    print(f"Installed isolated preview in {arguments.project / 'TerrainWaterPreview'}")
