"""Choose real reference terrain, measure it, and score generated maps against it.

Data: USGS 3DEP elevation and NHDPlus HR hydrography (public domain).
Downloads are cached under generated/references.
"""

import argparse
import hashlib
import io
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from terrain_water import metrics

ROOT = Path(__file__).resolve().parents[1]
SITES = ROOT / "references" / "hills-sites.json"
RANGES = ROOT / "references" / "hills-measured.json"
# Meander wavelength is about 11 channel widths in published river surveys
# (Leopold and Wolman, 1960). Widths cannot be read from these tiles.
WAVELENGTH_WIDTHS = [7.0, 15.0]
# Only an excess of closed hollows is a defect, and no miss is tolerated there.
UPPER_LIMIT_ONLY = "undrained_share"
TERRAIN_MEASURES = (
    "relief_m", "median_slope_deg", "steep_slope_deg", "undrained_share", "valley_depth_m",
    "profile_concavity", "junction_angle_deg", "channel_direction_spread",
)
CACHE = ROOT / "generated" / "references"
ELEVATION = (
    "https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer/exportImage"
)
HYDRO = "https://hydro.nationalmap.gov/arcgis/rest/services/NHDPlus_HR/MapServer"
ALBERS = 5070
SIZE_M = 4000.0
NODES = round(SIZE_M / metrics.SPACING_M) + 1
# Hill country with natural lakes, spread over unrelated geology (lon/lat boxes).
REGIONS = {
    "vermont_piedmont": (-72.60, 43.80, -72.05, 44.70),
    "pennsylvania_new_york": (-76.60, 41.50, -75.40, 42.20),
    "western_maine": (-70.90, 44.20, -69.90, 45.00),
    "okanogan_highlands": (-119.20, 48.40, -117.60, 48.98),
    "oregon_coast_range": (-124.00, 43.40, -123.30, 45.20),
    "california_coast_range": (-123.70, 39.00, -122.50, 41.00),
}
PER_REGION = 4
RELIEF_M = (50.0, 300.0)


def _request(url: str, parameters: dict, attempts: int = 7) -> bytes:
    """POST with retries, caching successful responses so interrupted runs resume."""
    data = urllib.parse.urlencode(parameters).encode()
    cached = CACHE / "http" / hashlib.sha256(url.encode() + data).hexdigest()
    if cached.exists():
        return cached.read_bytes()
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(url, data=data, timeout=120) as response:
                payload = response.read()
            if payload[:9] == b'{"error":':
                raise OSError(payload[:200].decode(errors="replace"))
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(payload)
            return payload
        except OSError:
            if attempt == attempts - 1:
                raise
            time.sleep(5 * (attempt + 1))
    raise AssertionError("unreachable")


def _query(layer: int, where: str, bounds, fields: str, *, in_sr: int = ALBERS) -> list[dict]:
    result = json.loads(_request(f"{HYDRO}/{layer}/query", {
        "f": "json", "where": where, "geometry": ",".join(map(str, bounds)),
        "geometryType": "esriGeometryEnvelope", "inSR": in_sr, "outSR": ALBERS,
        "spatialRel": "esriSpatialRelIntersects", "outFields": fields,
    }))
    if "error" in result:
        raise OSError(f"Layer {layer}: {result['error']}")
    return [
        {"attributes": {k.lower(): v for k, v in f["attributes"].items()},
         "geometry": f["geometry"]}
        for f in result["features"]
    ]


def _elevation(origin) -> np.ndarray:
    half = metrics.SPACING_M / 2
    payload = _request(ELEVATION, {
        "f": "image", "format": "tiff", "pixelType": "F32", "bboxSR": ALBERS,
        "imageSR": ALBERS, "size": f"{NODES},{NODES}",
        "interpolation": "RSP_BilinearInterpolation",
        "bbox": f"{origin[0] - half},{origin[1] - half},"
                f"{origin[0] + SIZE_M + half},{origin[1] + SIZE_M + half}",
    })
    z = np.array(Image.open(io.BytesIO(payload)), dtype=float)[::-1].copy()
    if z.shape != (NODES, NODES) or not np.isfinite(z).all() or z.min() < -500:
        raise ValueError("Elevation tile is incomplete")
    return z


def _lake_mask(rings, origin) -> np.ndarray:
    image = Image.new("1", (NODES, NODES))
    draw = ImageDraw.Draw(image)
    # Esri outer rings are clockwise; counterclockwise rings are islands.
    for ring in sorted(rings, key=_signed_area):
        pixels = (np.asarray(ring)[:, :2] - origin) / metrics.SPACING_M
        draw.polygon([tuple(p) for p in pixels.tolist()], fill=int(_signed_area(ring) < 0))
    return np.array(image, dtype=bool)


def _signed_area(ring) -> float:
    x, y = np.asarray(ring)[:, :2].T
    return float(np.sum(x[:-1] * y[1:] - x[1:] * y[:-1]) / 2)


def _clip(line: np.ndarray, origin) -> list[np.ndarray]:
    inside = np.all((line >= origin) & (line <= origin + SIZE_M), axis=1)
    pieces = np.split(line, np.flatnonzero(np.diff(inside)) + 1)
    states = np.split(inside, np.flatnonzero(np.diff(inside)) + 1)
    return [p for p, s in zip(pieces, states, strict=True) if s[0] and len(p) > 1]


def _main_river(origin) -> tuple[list[np.ndarray], float, float | None]:
    """Channel pieces of the largest river in the box, excluding lake crossings.

    Also returns its drainage area and NHDPlus level path.
    """
    box = (*origin, *(origin + SIZE_M))
    lakes = {
        f["attributes"]["permanent_identifier"]
        for f in _query(9, "ftype=390 AND areasqkm>0.01", box, "permanent_identifier")
    }
    flows = [
        f for f in _query(3, "ftype IN (460,558)", box,
                          "levelpathi,hydroseq,totdasqkm,wbarea_permanent_identifier")
        if f["attributes"]["levelpathi"] is not None
    ]
    if not flows:
        return [], 0.0, None
    largest = max(flows, key=lambda f: f["attributes"]["totdasqkm"] or 0)["attributes"]
    chosen = sorted(
        (f for f in flows if f["attributes"]["levelpathi"] == largest["levelpathi"]
         and f["attributes"]["wbarea_permanent_identifier"] not in lakes),
        key=lambda f: -f["attributes"]["hydroseq"],
    )
    merged: list[np.ndarray] = []
    for flow in chosen:
        for path in flow["geometry"]["paths"]:
            line = np.asarray(path)[:, :2]
            if merged and np.linalg.norm(merged[-1][-1] - line[0]) < 1:
                merged[-1] = np.vstack((merged[-1], line[1:]))
            else:
                merged.append(line)
    pieces = [p - origin for line in merged for p in _clip(line, origin)]
    return pieces, float(largest["totdasqkm"]), largest["levelpathi"]


def _length(lines) -> float:
    return float(sum(np.linalg.norm(np.diff(p, axis=0), axis=1).sum() for p in lines))


def select() -> None:
    """Pick sites by rule. Writes the committed site list; rejects are not recorded."""
    sites = []
    for region, bounds in REGIONS.items():
        lakes = _query(
            9, "ftype=390 AND areasqkm>=0.03 AND areasqkm<=0.8", bounds,
            "nhdplusid,areasqkm,gnis_name,permanent_identifier", in_sr=4326,
        )
        order = np.random.default_rng(101).permutation(len(lakes))
        found, tried = 0, 0
        for i in order:
            if found == PER_REGION or tried == 200:
                break
            tried += 1
            lake = lakes[i]
            name = lake["attributes"]["gnis_name"] or ""
            if "Reservoir" in name or "Log Pond" in name:
                continue
            points = np.concatenate([np.asarray(r)[:, :2] for r in lake["geometry"]["rings"]])
            center = (points.min(axis=0) + points.max(axis=0)) / 2
            origin = np.round(center - SIZE_M / 2)
            near = (*(points.min(axis=0) - 150), *(points.max(axis=0) + 150))
            through = _query(
                3, f"wbarea_permanent_identifier='{lake['attributes']['permanent_identifier']}'",
                near, "levelpathi,totdasqkm",
            )
            if not through:
                continue
            crossing = max(through, key=lambda f: f["attributes"]["totdasqkm"] or 0)["attributes"]
            if not 5 <= (crossing["totdasqkm"] or 0) <= 500:
                continue
            if _query(2, "ftype=343", near, "ftype") or _query(7, "ftype=343", near, "ftype"):
                continue
            if any(np.linalg.norm(origin - s["origin_albers_m"]) < SIZE_M for s in sites):
                continue
            river, drained, path = _main_river(origin)
            if path != crossing["levelpathi"] or drained > 500 or _length(river) < 1500:
                continue
            try:
                z = _elevation(origin)
            except ValueError:
                continue
            relief = float(np.subtract(*np.percentile(z, (95, 5))))
            if not RELIEF_M[0] <= relief <= RELIEF_M[1]:
                continue
            found += 1
            sites.append({
                "id": f"{region}_{found}", "region": region,
                "origin_albers_m": origin.tolist(),
                "lake_nhdplusid": int(lake["attributes"]["nhdplusid"]),
                "lake_name": lake["attributes"]["gnis_name"],
                "main_river_drainage_km2": round(drained, 1),
            })
            print(f"{sites[-1]['id']}: {sites[-1]['lake_name']} relief={relief:.0f} m", flush=True)
        print(f"{region}: {found} of {tried} candidates, {len(lakes)} lakes", flush=True)
    SITES.parent.mkdir(exist_ok=True)
    SITES.write_text(json.dumps({"size_m": SIZE_M, "crs": "EPSG:5070", "sites": sites},
                                indent=2) + "\n", encoding="utf-8")


def fetch(site: dict) -> tuple[np.ndarray, np.ndarray, list[np.ndarray]]:
    x, y = site["origin_albers_m"]
    path = CACHE / f"{site['lake_nhdplusid']}_{x:.0f}_{y:.0f}.npz"
    if not path.exists():
        origin = np.asarray(site["origin_albers_m"])
        lake = _query(9, f"nhdplusid={site['lake_nhdplusid']}",
                      (*origin, *(origin + SIZE_M)), "nhdplusid")
        if len(lake) != 1:
            raise ValueError(f"{site['id']}: reference lake not found")
        river, _, _ = _main_river(origin)
        CACHE.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            path, z=_elevation(origin),
            lake=_lake_mask(lake[0]["geometry"]["rings"], origin),
            **{f"river_{i}": piece for i, piece in enumerate(river)},
        )
    with np.load(path) as data:
        river = [data[k] for k in data.files if k.startswith("river_")]
        return data["z"], data["lake"], river


def _level_lake(z: np.ndarray, lake: np.ndarray) -> np.ndarray:
    return np.where(lake, np.median(z[lake]), z) if lake.any() else z


def measure_site(site: dict) -> dict:
    z, lake, river = fetch(site)
    return {
        **metrics.terrain_metrics(_level_lake(z, lake), lake),
        **metrics.lake_metrics(lake),
        "sinuosity": metrics.sinuosity(river),
    }


def _main_stem(reaches: list[dict]) -> list[dict]:
    """The river through the lake, or else the widest, in pieces split at lakes.

    Reference sites are chosen so their largest river flows through the lake.
    """
    by_id = {r["id"]: r for r in reaches}
    upstream: dict[int, list[dict]] = {}
    for reach in reaches:
        upstream.setdefault(reach["downstream_reach"], []).append(reach)
    spill = next((r for r in reaches if r["start_lake_id"] >= 0), None)
    node = spill or max(upstream[-1], key=lambda r: r["width_m"][-1])
    chain = [node]
    while node["id"] in upstream:
        node = max(upstream[node["id"]], key=lambda r: r["width_m"][-1])
        chain.append(node)
    chain.reverse()
    while chain[-1]["downstream_reach"] in by_id:
        chain.append(by_id[chain[-1]["downstream_reach"]])
    pieces: list[list[dict]] = [[]]
    for reach in chain:
        if reach["start_lake_id"] >= 0 and pieces[-1]:
            pieces.append([])
        pieces[-1].append(reach)
    return [{
        "xy": np.concatenate([r["points_xy_m"] for r in piece]),
        "width": float(np.median(np.concatenate([r["width_m"] for r in piece]))),
    } for piece in pieces]


def measure_map(
    z: np.ndarray, surface: np.ndarray, depth: np.ndarray, lake_id: np.ndarray,
    spacing: float, rivers: list[dict] | None,
) -> dict:
    """Measure a map at the 8 m reference spacing."""
    stride = metrics.SPACING_M / spacing
    if stride != int(stride) or stride < 1:
        raise ValueError("Map spacing must divide the 8 m measurement spacing")
    take = slice(None, None, int(stride))
    wet = depth[take, take] > 0
    lake = (lake_id[take, take] >= 0) & wet
    # Elevation surveys see the water surface, not the bed.
    z = np.where(wet, surface[take, take], z[take, take])
    if z.shape != (NODES, NODES):
        raise ValueError("Only 4 km maps can be compared with the references")
    result = {**metrics.terrain_metrics(z, lake), **metrics.lake_metrics(lake)}
    result["sinuosity"] = result["wavelength_widths"] = None
    if rivers:
        stems = _main_stem(rivers)
        result["sinuosity"] = metrics.sinuosity([s["xy"] for s in stems])
        stem = max(stems, key=lambda s: len(s["xy"]))
        wavelength = metrics.meander_wavelength(stem["xy"], stem["width"])
        if wavelength and (result["sinuosity"] or 0) >= 1.1:
            result["wavelength_widths"] = wavelength / stem["width"]
    return result


def _rivers(source: Path) -> list[dict] | None:
    path = source / "rivers.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def measure_bundle(source: Path) -> dict:
    """Measure a generate, meander, landscape or earlier river bundle."""
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    with np.load(source / "fields.npz", allow_pickle=False) as data:
        if "water_elevation_m" in data.files:
            surface, depth = data["water_elevation_m"], data["water_depth_m"]
        else:
            surface, depth = data["lake_water_elevation_m"], data["lake_depth_m"]
        return measure_map(
            data["elevation_m"], surface, depth, data["lake_id"],
            manifest["coordinates"]["spacing_m"], _rivers(source),
        )


def hard_checks(source: Path) -> dict:
    """Requirements with no tolerance: downhill water and a lake that a river crosses."""
    reaches = _rivers(source)
    return check_water(reaches) if reaches is not None else {"river_paths_exported": False}


def check_water(reaches: list[dict]) -> dict:
    by_id = {r["id"]: r for r in reaches}
    downhill = all(np.all(np.diff(r["water_elevation_m"]) <= 1e-6) for r in reaches) and all(
        by_id[r["downstream_reach"]]["water_elevation_m"][0] <= r["water_elevation_m"][-1] + 1e-6
        for r in reaches if r["downstream_reach"] in by_id
    )
    entered = {r["end_lake_id"] for r in reaches} - {-1}
    left = {r["start_lake_id"] for r in reaches} - {-1}
    return {
        "water_flows_downhill": bool(downhill),
        "river_enters_and_leaves_lake": bool(entered & left),
    }


def judge(values: dict, references: list[dict]) -> list[str]:
    """Names of measurements that are missing or outside the reference ranges."""
    failed = []
    for name in references[0]:
        known = [r[name] for r in references if r[name] is not None]
        value = values.get(name)
        low = -np.inf if name == UPPER_LIMIT_ONLY else min(known)
        if value is None or not low <= value <= max(known):
            failed.append(name)
    return failed


def allowed_misses(references: list[dict], share: float = 0.9) -> tuple[int, list[int]]:
    """Leave-one-out: the fewest misses that lets `share` of real sites pass."""
    misses = sorted(
        len(judge(site, references[:i] + references[i + 1:]))
        for i, site in enumerate(references)
    )
    return misses[int(np.ceil(share * len(misses))) - 1], misses


def measure() -> None:
    sites = [
        site for site in json.loads(SITES.read_text(encoding="utf-8"))["sites"]
        if "excluded" not in site
    ]
    results = {site["id"]: measure_site(site) for site in sites}
    _sheet(sites, CACHE / "sites.png")
    allowed, misses = allowed_misses(list(results.values()))
    RANGES.write_text(json.dumps({
        "allowed_misses": allowed, "leave_one_out_misses": misses,
        "wavelength_widths": WAVELENGTH_WIDTHS, "sites": results,
    }, indent=2) + "\n", encoding="utf-8")
    print(f"{len(results)} sites; leave-one-out misses {misses}; allowed {allowed}")
    for name in next(iter(results.values())):
        known = [r[name] for r in results.values() if r[name] is not None]
        print(f"{name:26} {min(known):9.3f} {np.median(known):9.3f} {max(known):9.3f}"
              f"  n={len(known)}")


def verdict(values: dict, hard: dict, ranges: dict) -> tuple[list[str], bool]:
    """Measures outside the real range, and whether the map passes."""
    failed = judge(values, list(ranges["sites"].values()))
    bends = values["wavelength_widths"]
    low, high = ranges["wavelength_widths"]
    if bends is not None and not low <= bends <= high:
        failed.append("wavelength_widths")
    passed = (
        all(hard.values()) and UPPER_LIMIT_ONLY not in failed
        and len(failed) <= ranges["allowed_misses"]
    )
    return failed, passed


def score(sources: list[Path], terrain_only: bool = False) -> None:
    ranges = json.loads(RANGES.read_text(encoding="utf-8"))
    references = list(ranges["sites"].values())
    if terrain_only:
        references = [{name: site[name] for name in TERRAIN_MEASURES} for site in references]
    for source in sources:
        values = measure_bundle(source)
        if terrain_only:
            failed = judge(values, references)
            values = {name: values[name] for name in TERRAIN_MEASURES}
            print(f"\n{source.name}: {len(failed)} of {len(values)} terrain measures outside")
            for name, value in values.items():
                shown = "n/a" if value is None else f"{value:.3f}"
                print(f"  {name:26} {shown:>9} {'outside' if name in failed else ''}")
            continue
        hard = hard_checks(source)
        failed, passed = verdict(values, hard, ranges)
        print(f"\n{source.name}: {'PASS' if passed else 'FAIL'}, {len(failed)} outside")
        for name, value in values.items():
            shown = "n/a" if value is None else f"{value:.3f}"
            print(f"  {name:26} {shown:>9} {'outside' if name in failed else ''}")
        for name, ok in hard.items():
            print(f"  {name:34} {'yes' if ok else 'NO'}")


def _sheet(sites: list[dict], output: Path) -> None:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.colors import LightSource
    from matplotlib.figure import Figure

    columns = 4
    rows = -(-len(sites) // columns)
    figure = Figure(figsize=(4 * columns, 4.2 * rows), layout="constrained")
    FigureCanvasAgg(figure)
    axes = np.atleast_1d(figure.subplots(rows, columns)).ravel()
    for axis in axes:
        axis.axis("off")
    for axis, site in zip(axes, sites, strict=False):
        z, lake, river = fetch(site)
        axis.imshow(LightSource(315, 40).hillshade(z, vert_exag=2, dx=8, dy=8),
                    cmap="gray", origin="lower", extent=[0, SIZE_M, 0, SIZE_M])
        axis.imshow(np.ma.masked_where(~lake, lake), origin="lower", cmap="winter",
                    extent=[0, SIZE_M, 0, SIZE_M])
        for line in river:
            axis.plot(*line.T, color="deepskyblue", linewidth=1)
        axis.set_title(f"{site['id']}\n{site['lake_name'] or 'unnamed lake'}", fontsize=10)
    figure.savefig(output, dpi=75)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("select", help="Choose new sites by rule (changes the reference set)")
    commands.add_parser("measure", help="Measure the committed sites")
    score_command = commands.add_parser("score", help="Judge generated bundles")
    score_command.add_argument("sources", type=Path, nargs="+")
    score_command.add_argument(
        "--terrain-only", action="store_true", help="Judge the land alone, before water",
    )
    args = parser.parse_args()
    if args.command == "select":
        select()
    elif args.command == "measure":
        measure()
    else:
        score(args.sources, args.terrain_only)


if __name__ == "__main__":
    main()
