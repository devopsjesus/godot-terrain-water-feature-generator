"""Terrain-guided river landforms; geometric synthesis, not a physical simulation."""

import hashlib
import json
import math
import tempfile
from dataclasses import asdict, dataclass, fields
from heapq import heapify, heappop, heappush
from pathlib import Path

import numpy as np
from scipy.ndimage import gaussian_filter, gaussian_filter1d, label, map_coordinates
from scipy.spatial import cKDTree


@dataclass(frozen=True)
class RiverStyle:
    seed: int = 42
    spacing_m: float = 2.0
    reference_area_m2: float = 100000.0
    reference_width_m: float = 12.0
    maximum_width_m: float = 60.0
    reference_depth_m: float = 1.2
    maximum_depth_m: float = 3.0
    bank_freeboard_m: float = 0.35
    meander_widths: float = 0.8
    wavelength_widths: float = 12.0
    valley_rise_m: float = 2.0
    floodplain_widths: float = 0.0
    floodplain_relief_m: float = 0.6
    lake_mouth_widths: float = 0.0

    def __post_init__(self) -> None:
        if type(self.seed) is not int or self.seed < 0:
            raise ValueError("seed must be a nonnegative integer")
        for field in fields(self):
            if field.name == "seed":
                continue
            value = getattr(self, field.name)
            if (
                field.name in ("floodplain_widths", "lake_mouth_widths")
                and type(value) in (int, float) and value == 0
            ):
                continue
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{field.name} must be finite and positive")
        if self.reference_width_m < 4 * self.spacing_m:
            raise ValueError("reference_width_m must span at least four output cells")
        if self.maximum_width_m < self.reference_width_m:
            raise ValueError("maximum_width_m must be at least reference_width_m")
        if self.maximum_depth_m < self.reference_depth_m:
            raise ValueError("maximum_depth_m must be at least reference_depth_m")
        if self.wavelength_widths < 8 or self.meander_widths > 2:
            raise ValueError("Use wavelength_widths >= 8 and meander_widths <= 2")
        if 0 < self.floodplain_widths < 1:
            raise ValueError("floodplain_widths must be zero (disabled) or at least one")
        if self.lake_mouth_widths and (
            not self.floodplain_widths or not 1 <= self.lake_mouth_widths <= 4
        ):
            raise ValueError("lake_mouth_widths requires floodplains and must be between 1 and 4")

    @classmethod
    def load(cls, path: Path) -> "RiverStyle":
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("River style must be a JSON object")
        unknown = set(data) - {field.name for field in fields(cls)}
        if unknown:
            raise ValueError(f"Unknown river style fields: {sorted(unknown)}")
        return cls(**data)


def _sample(array: np.ndarray, xy: np.ndarray, dx: float, *, order: int = 1) -> np.ndarray:
    return map_coordinates(array, (xy[:, 1] / dx, xy[:, 0] / dx), order=order, mode="nearest")


def _load(source: Path) -> tuple[dict, dict, list, bytes]:
    payload = (source / "manifest.json").read_bytes()
    manifest = json.loads(payload)
    if not isinstance(manifest, dict):
        raise ValueError("Regional manifest must be an object")
    coordinates = manifest.get("coordinates", {})
    if (
        manifest.get("schema_version") != 1
        or coordinates.get("sample_location") != "nodes"
        or coordinates.get("origin") != [0.0, 0.0]
        or coordinates.get("units") != "m"
    ):
        raise ValueError("Procedural rivers require a version-1 regional SI node-grid bundle")
    for name in ("fields.npz", "lakes.json"):
        expected = manifest.get("sha256", {}).get(name)
        if expected is None or hashlib.sha256((source / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Regional {name} checksum mismatch or missing checksum")
    dx, shape = coordinates.get("spacing_m"), coordinates.get("shape_yx")
    if (
        type(dx) not in (int, float) or not math.isfinite(dx) or dx <= 0
        or not isinstance(shape, list) or len(shape) != 2
        or any(type(n) is not int or n < 3 for n in shape)
    ):
        raise ValueError("Invalid regional grid coordinates")
    required = (
        "elevation_m", "drainage_area_m2", "lake_id", "lake_water_elevation_m",
        "node_status", "channel_edges",
    )
    with np.load(source / "fields.npz", allow_pickle=False) as archive:
        if not set(required).issubset(archive.files):
            raise ValueError("Regional bundle lacks required terrain/drainage/lake fields")
        arrays = {name: archive[name].copy() for name in required}
        if "wetland_candidate_weight" in archive.files:
            arrays["wetland_candidate_weight"] = archive["wetland_candidate_weight"].copy()
    for name, array in arrays.items():
        if array.dtype.kind not in "fi" or not np.isfinite(array).all():
            raise ValueError(f"Invalid regional field: {name}")
        if name != "channel_edges" and array.shape != tuple(shape):
            raise ValueError(f"Wrong regional field shape: {name}")
    if "wetland_candidate_weight" in arrays and np.any(
        (arrays["wetland_candidate_weight"] < 0) | (arrays["wetland_candidate_weight"] > 1)
    ):
        raise ValueError("wetland_candidate_weight must be between zero and one")
    if np.any(arrays["drainage_area_m2"] < 0):
        raise ValueError("Drainage areas must be nonnegative")
    if any(arrays[name].dtype.kind != "i" for name in ("lake_id", "node_status", "channel_edges")):
        raise ValueError("Lake IDs, node statuses and channel edges must be integers")
    lakes = json.loads((source / "lakes.json").read_text(encoding="utf-8"))
    if not isinstance(lakes, list):
        raise ValueError("Lake metadata must be a list")
    ids = set()
    for lake in lakes:
        if (
            not isinstance(lake, dict) or type(lake.get("id")) is not int
            or lake["id"] < 0 or lake["id"] in ids
            or type(lake.get("outlet_node")) is not int
            or not 0 <= lake["outlet_node"] < math.prod(shape)
            or type(lake.get("stage_m")) not in (int, float)
            or not math.isfinite(lake["stage_m"])
        ):
            raise ValueError("Invalid lake ID, outlet or stage")
        ids.add(lake["id"])
        mask = arrays["lake_id"] == lake["id"]
        if not mask.any() or not np.allclose(
            arrays["lake_water_elevation_m"][mask], lake["stage_m"], rtol=0, atol=1e-8,
        ):
            raise ValueError("Lake fields disagree with lake metadata")
    if set(np.unique(arrays["lake_id"])) - {-1} != ids:
        raise ValueError("Lake IDs do not match lake metadata")
    return manifest, arrays, lakes, payload


def _network(arrays: dict, lakes: list) -> tuple[list[list[int]], list[int], dict[int, int]]:
    edges = arrays["channel_edges"]
    size = arrays["elevation_m"].size
    if (
        edges.ndim != 2 or edges.shape[1] != 2 or not len(edges)
        or edges.min() < 0 or edges.max() >= size or np.any(edges[:, 0] == edges[:, 1])
        or len(np.unique(edges[:, 0])) != len(edges)
    ):
        raise ValueError("Channel graph needs nonempty, unique, valid downstream edges")
    outgoing = {int(a): int(b) for a, b in edges}
    ncols = arrays["elevation_m"].shape[1]
    lake_ids = arrays["lake_id"].ravel()
    for lake in lakes:
        outlet = lake["outlet_node"]
        if outlet in outgoing:
            row, col = divmod(outlet, ncols)
            neighbors = [
                rr * ncols + cc
                for rr in range(max(0, row - 1), min(row + 2, arrays["lake_id"].shape[0]))
                for cc in range(max(0, col - 1), min(col + 2, ncols))
                if lake_ids[rr * ncols + cc] == lake["id"]
            ]
            if not neighbors:
                raise ValueError("Active lake outlet has no neighboring lake node")
            anchor = min(neighbors, key=lambda n: (
                (n // ncols - row) ** 2 + (n % ncols - col) ** 2, n,
            ))
            if anchor in outgoing and outgoing[anchor] != outlet:
                raise ValueError("Lake outlet anchor conflicts with the channel graph")
            outgoing[anchor] = outlet
    incoming = {n: 0 for n in set(outgoing) | set(outgoing.values())}
    for node in outgoing.values():
        incoming[node] += 1
    counts = incoming.copy()
    queue = sorted(n for n, count in counts.items() if count == 0)
    order = []
    for node in queue:
        order.append(node)
        if node in outgoing:
            receiver = outgoing[node]
            counts[receiver] -= 1
            if counts[receiver] == 0:
                queue.append(receiver)
    if len(order) != len(incoming):
        raise ValueError("Channel graph contains a cycle")
    for node in incoming.keys() - outgoing.keys():
        if lake_ids[node] < 0 and arrays["node_status"].ravel()[node] == 0:
            raise ValueError("Channel terminates inland without a lake")
    chains = []
    for start in sorted(outgoing):
        if incoming[start] == 1:
            continue
        chain = [start, outgoing[start]]
        while chain[-1] in outgoing and incoming[chain[-1]] == 1:
            chain.append(outgoing[chain[-1]])
        chains.append(chain)
    return chains, order, outgoing


def _cross(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


def _anchor_envelope(distance: np.ndarray, width: np.ndarray, broad: bool) -> np.ndarray:
    if not broad:
        return np.sin(np.pi * distance / distance[-1]) ** 2
    taper_length = min(0.25 * distance[-1], 3 * float(np.mean(width)))
    taper = np.clip(np.minimum(distance, distance[-1] - distance) / taper_length, 0, 1)
    return taper**2 * (3 - 2 * taper)


def _confine_widths(xy: np.ndarray, width: np.ndarray, water: np.ndarray,
                   terrain: np.ndarray, dx: float, style: RiverStyle) -> np.ndarray:
    tangent = np.gradient(xy, axis=0)
    tangent /= np.maximum(np.linalg.norm(tangent, axis=1)[:, None], 1e-12)
    normal = np.column_stack((-tangent[:, 1], tangent[:, 0]))
    fractions = np.linspace(0, 1, max(33, math.ceil(float(np.max(width)) / dx) + 1))
    offsets = normal[:, None, :] * width[:, None, None] / 2 * fractions[None, :, None]
    left = _sample(terrain, (xy[:, None, :] + offsets).reshape(-1, 2), dx)
    right = _sample(terrain, (xy[:, None, :] - offsets).reshape(-1, 2), dx)
    excess = np.maximum(left, right).reshape(len(xy), -1) - (
        water + style.bank_freeboard_m + style.valley_rise_m
    )[:, None]
    blocked = excess > 0
    first = np.argmax(blocked, axis=1)
    previous = np.maximum(first - 1, 0)
    low, high = previous / (len(fractions) - 1), first / (len(fractions) - 1)
    for _ in range(12):
        middle = (low + high) / 2
        offset = normal * (width * middle / 2)[:, None]
        fits = np.maximum(
            _sample(terrain, xy + offset, dx), _sample(terrain, xy - offset, dx),
        ) <= water + style.bank_freeboard_m + style.valley_rise_m
        low, high = np.where(fits, middle, low), np.where(fits, high, middle)
    return np.minimum(width, np.where(
        np.any(blocked, axis=1), np.maximum(4 * style.spacing_m, width * low), width,
    ))


def _join_widths(reaches: list[dict], style: RiverStyle) -> None:
    anchors, neighbors, arcs = {}, {}, []
    for r in reaches:
        arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(r["xy"], axis=0), axis=1))]
        if style.floodplain_widths:
            limited = np.minimum.accumulate(r["width"] - 0.1 * arc) + 0.1 * arc
            r["width"] = np.maximum(
                4 * style.spacing_m,
                np.minimum.accumulate((limited + 0.1 * arc)[::-1])[::-1] - 0.1 * arc,
            )
        arcs.append(arc)
        start, end = r["start_node"], r["end_node"]
        for node, distance in ((start, arc), (end, arc[-1] - arc)):
            anchors[node] = min(
                anchors.get(node, np.inf), float(np.min(r["width"] + 0.1 * distance)),
            )
        neighbors.setdefault(start, []).append((end, 0.1 * arc[-1]))
        neighbors.setdefault(end, []).append((start, 0.1 * arc[-1]))
    queue = [(width, node) for node, width in anchors.items()]
    heapify(queue)
    while queue:
        width, node = heappop(queue)
        if width > anchors[node]:
            continue
        for neighbor, cost in neighbors[node]:
            if width + cost < anchors[neighbor]:
                anchors[neighbor] = width + cost
                heappush(queue, (width + cost, neighbor))
    for r, arc in zip(reaches, arcs, strict=True):
        r["width"] = np.minimum.reduce((
            r["width"], anchors[r["start_node"]] + 0.1 * arc,
            anchors[r["end_node"]] + 0.1 * (arc[-1] - arc),
        ))
        r["depth"] = np.minimum(
            style.maximum_depth_m, style.reference_depth_m
            * (r["width"] / style.reference_width_m) ** 0.45,
        )


def _intersects(reaches: list[dict]) -> bool:
    starts = np.concatenate([r["xy"][:-1] for r in reaches])
    ends = np.concatenate([r["xy"][1:] for r in reaches])
    owners = np.concatenate([np.full(len(r["xy"]) - 1, i) for i, r in enumerate(reaches)])
    local = np.concatenate([np.arange(len(r["xy"]) - 1) for r in reaches])
    vectors = ends - starts
    lengths = np.linalg.norm(vectors, axis=1)
    if np.any(lengths < 1e-9):
        return True
    pairs = cKDTree((starts + ends) / 2).query_pairs(float(lengths.max()), output_type="ndarray")
    if not len(pairs):
        return False
    a, b = pairs.T
    pairs = pairs[~((owners[a] == owners[b]) & (np.abs(local[a] - local[b]) <= 1))]
    for a, b in pairs:
        denominator = _cross(vectors[a], vectors[b])
        delta = starts[b] - starts[a]
        if abs(denominator) < 1e-10:
            if abs(_cross(delta, vectors[a])) > 1e-8:
                continue
            t = np.dot(delta, vectors[a]) / lengths[a] ** 2
            u = t + np.dot(vectors[b], vectors[a]) / lengths[a] ** 2
            overlap = min(1, max(t, u)) - max(0, min(t, u))
            if overlap > 1e-8:
                return True
            if overlap < -1e-8:
                continue
            point = starts[a] + np.clip(max(0, min(t, u)), 0, 1) * vectors[a]
        else:
            t = _cross(delta, vectors[b]) / denominator
            u = _cross(delta, vectors[a]) / denominator
            if not (-1e-8 <= t <= 1 + 1e-8 and -1e-8 <= u <= 1 + 1e-8):
                continue
            point = starts[a] + t * vectors[a]
        first, second = reaches[owners[a]], reaches[owners[b]]
        shared = set((first["start_node"], first["end_node"])) & set((
            second["start_node"], second["end_node"],
        ))
        if not any(
            np.linalg.norm(point - first["xy"][0 if node == first["start_node"] else -1])
            < 1e-7 for node in shared
        ):
            return True
    return False


def _endpoint_curve(xy: np.ndarray, direction: np.ndarray, span: float, *, start=False):
    if start:
        return _endpoint_curve(xy[::-1], -direction, span)[::-1]
    arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
    span = min(span, 0.4 * arc[-1])
    begin = arc[-1] - span
    point = np.array([np.interp(begin, arc, xy[:, axis]) for axis in (0, 1)])
    gradient = np.gradient(xy, arc, axis=0)
    tangent = np.array([np.interp(begin, arc, gradient[:, axis]) for axis in (0, 1)])
    tangent /= np.linalg.norm(tangent)
    selected = arc >= begin
    t = ((arc[selected] - begin) / span)[:, None]
    result = xy.copy()
    result[selected] = (
        (2 * t**3 - 3 * t**2 + 1) * point
        + (t**3 - 2 * t**2 + t) * span * tangent
        + (-2 * t**3 + 3 * t**2) * xy[-1]
        + (t**3 - t**2) * span * direction
    )
    result[-1] = xy[-1]
    return result


def _fits_corridor(xy: np.ndarray, base: np.ndarray, arrays: dict, dx: float,
                   style: RiverStyle) -> bool:
    bounds = (np.array(arrays["elevation_m"].shape[::-1]) - 1) * dx
    return bool(
        np.all((xy >= 0) & (xy <= bounds))
        and np.array_equal(
            _sample(arrays["lake_id"], xy, dx, order=0),
            _sample(arrays["lake_id"], base, dx, order=0),
        )
        and np.all(
            _sample(arrays["elevation_m"], xy, dx)
            <= _sample(arrays["elevation_m"], base, dx) + style.valley_rise_m
        )
    )


def _confluence_directions(incoming: list[dict], downstream: dict) -> tuple[list, np.ndarray]:
    directions = []
    for r in [*incoming, downstream]:
        xy = r["xy"]
        if r is not downstream:
            xy = xy[::-1]
        arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
        probe = min(0.25 * float(np.mean(r["width"])), 0.1 * arc[-1])
        direction = np.array([np.interp(probe, arc, xy[:, axis]) for axis in (0, 1)]) - xy[0]
        direction /= np.linalg.norm(direction)
        directions.append(direction if r is downstream else -direction)
    return directions[:-1], directions[-1]


def _place_meanders(reaches: list[dict], arrays: dict, dx: float, style: RiverStyle) -> int:
    placed = [{**r, "xy": r["base_xy"]} for r in reaches]
    if _intersects(placed):
        raise ValueError("Source channel graph has geometric crossings without shared junctions")
    order = sorted(range(len(reaches)), key=lambda i: (
        -reaches[i]["upstream_area_m2"],
        -float(np.linalg.norm(np.diff(reaches[i]["base_xy"], axis=0), axis=1).sum()),
        i,
    ))
    constrained = 0
    for i in order:
        r = reaches[i]
        baseline = r.get("smooth_xy", r["base_xy"])
        placed[i]["xy"] = baseline
        if (
            not _fits_corridor(baseline, r["base_xy"], arrays, dx, style)
            or _intersects(placed)
        ):
            baseline = r["base_xy"]
        for strength in (1.0, 0.75, 0.5, 0.25, 0.0):
            candidate = baseline + strength * (r["xy"] - baseline)
            placed[i]["xy"] = candidate
            if (
                _fits_corridor(candidate, r["base_xy"], arrays, dx, style)
                and not _intersects(placed)
            ):
                break
        else:
            raise RuntimeError(f"Unable to place meandering reach {r['id']} without a crossing")
        constrained += strength < 1
        r["meander_scale"] *= strength
    for r, positioned in zip(reaches, placed, strict=True):
        r["xy"] = positioned["xy"]
    return constrained


def _round_confluences(reaches: list[dict], arrays: dict, dx: float, style: RiverStyle) -> dict:
    starts = {r["start_node"]: r for r in reaches}
    ends = {}
    for r in reaches:
        r["unblended_xy"] = r["xy"].copy()
        ends.setdefault(r["end_node"], []).append(r)
    records = []
    for node, incoming in sorted(ends.items()):
        if len(incoming) < 2 or node not in starts:
            continue
        downstream = starts[node]
        before, exit_direction = _confluence_directions(incoming, downstream)
        angles = [
            float(np.degrees(np.arccos(np.clip(v @ exit_direction, -1, 1)))) for v in before
        ]
        strength = 0.0
        if max(angles) > 60:
            areas = np.array([r["upstream_area_m2"] for r in incoming])
            weights = (
                areas / areas.sum() if areas.sum() > 0 else np.full(len(areas), 1 / len(areas))
            )
            shared = 2 * exit_direction + np.sum(np.array(before) * weights[:, None], axis=0)
            shared /= np.linalg.norm(shared)
            primary = int(np.argmax(areas))
            affected = [*incoming, downstream]
            original = [r["xy"].copy() for r in affected]
            targets = []
            for i, (r, direction) in enumerate(zip(incoming, before, strict=True)):
                target = shared if i == primary else shared + direction
                if np.linalg.norm(target) < 1e-8:
                    target = shared
                target = target / np.linalg.norm(target)
                targets.append(_endpoint_curve(r["xy"], target, 3 * r["width"][-1]))
            targets.append(_endpoint_curve(
                downstream["xy"], shared, 3 * downstream["width"][0], start=True,
            ))
            for trial in (1.0, 0.5, 0.25):
                for r, old, target in zip(affected, original, targets, strict=True):
                    r["xy"] = old + trial * (target - old)
                after, exit_after = _confluence_directions(incoming, downstream)
                improved = max(
                    float(np.degrees(np.arccos(np.clip(v @ exit_after, -1, 1)))) for v in after
                ) < max(angles) - 1
                if improved and all(
                    _fits_corridor(r["xy"], r["base_xy"], arrays, dx, style) for r in affected
                ) and not _intersects(reaches):
                    strength = trial
                    break
            if strength == 0:
                for r, old in zip(affected, original, strict=True):
                    r["xy"] = old
        after, exit_direction = _confluence_directions(incoming, downstream)
        downstream["confluence_strength"] = strength
        records.append({
            "source_node": node, "xy_m": downstream["xy"][0].tolist(),
            "width_m": float(downstream["width"][0]), "strength": strength,
            "incoming_reaches": [r["id"] for r in incoming],
            "before_angles_deg": angles,
            "after_angles_deg": [
                float(np.degrees(np.arccos(np.clip(v @ exit_direction, -1, 1)))) for v in after
            ],
        })
    return {
        "confluence_count": len(records),
        "rounded_confluences": sum(r["strength"] > 0 for r in records),
        "constrained_confluences": sum(
            max(r["before_angles_deg"]) > 60
            and (r["strength"] < 1 or max(r["after_angles_deg"]) > 60) for r in records
        ),
        "confluences": records,
    }


def _paths(arrays: dict, lakes: list, dx: float, style: RiverStyle) -> tuple[list[dict], dict]:
    chains, order, outgoing = _network(arrays, lakes)
    bed, area = arrays["elevation_m"].ravel(), arrays["drainage_area_m2"].ravel()
    ids = arrays["lake_id"].ravel()
    stages = bed - style.bank_freeboard_m
    for lake in lakes:
        stages[ids == lake["id"]] = lake["stage_m"]
    for node in reversed(order):
        if node in outgoing:
            downstream = stages[outgoing[node]]
            if ids[node] >= 0 and downstream > stages[node] + 1e-8:
                raise ValueError("A lake cannot drain to a higher procedural water surface")
            stages[node] = max(stages[node], downstream)
    widths = np.minimum(
        style.maximum_width_m, style.reference_width_m
        * np.maximum(area / style.reference_area_m2, 1) ** 0.3,
    )
    depths = np.minimum(
        style.maximum_depth_m,
        style.reference_depth_m * (widths / style.reference_width_m) ** 0.45,
    )
    ncols = arrays["elevation_m"].shape[1]
    for global_scale in (1.0, 0.5, 0.25, 0.0):
        reaches, constrained = [], 0
        for index, chain in enumerate(chains):
            nodes = np.array(chain)
            original = np.column_stack((nodes % ncols, nodes // ncols)) * dx
            distances = np.r_[0, np.cumsum(np.linalg.norm(np.diff(original, axis=0), axis=1))]
            s = np.linspace(
                0, distances[-1], max(3, math.ceil(distances[-1] / style.spacing_m) + 1),
            )
            base = np.column_stack([np.interp(s, distances, original[:, axis]) for axis in (0, 1)])
            width = np.interp(s, distances, widths[nodes])
            depth = np.interp(s, distances, depths[nodes])
            sigma = max(1.0, float(np.mean(width)) / style.spacing_m)
            smooth = gaussian_filter1d(base, sigma, axis=0, mode="nearest")
            correction = np.linspace(base[0] - smooth[0], base[-1] - smooth[-1], len(s))
            smooth += correction
            tangent = np.gradient(smooth, axis=0)
            tangent /= np.maximum(np.linalg.norm(tangent, axis=1)[:, None], 1e-12)
            normal = np.column_stack((-tangent[:, 1], tangent[:, 0]))
            phase = np.random.default_rng(np.random.SeedSequence([style.seed, index])).uniform(
                0, 2 * np.pi,
            )
            envelope = _anchor_envelope(s, width, bool(style.floodplain_widths))
            wavelength = style.wavelength_widths * np.mean(width)
            maturity = min(1.0, (s[-1] / wavelength) ** 2) if style.floodplain_widths else 1.0
            offset = (
                style.meander_widths * width * envelope * maturity
                * np.sin(2 * np.pi * s / wavelength + phase)
            )
            water = np.interp(s, distances, stages[nodes])
            filtered = gaussian_filter1d(water, sigma, mode="nearest")
            filtered += np.linspace(water[0] - filtered[0], water[-1] - filtered[-1], len(s))
            water = np.maximum.accumulate(filtered[::-1])[::-1]
            water[0], water[-1] = stages[nodes[0]], stages[nodes[-1]]
            if np.any(np.diff(water) > 1e-8):
                raise RuntimeError("Procedural water surface rises downstream")
            baseline = base
            if style.floodplain_widths:
                for smooth_scale in (1.0, 0.5, 0.25, 0.125, 0.0625):
                    trial = base + smooth_scale * (smooth - base)
                    if _fits_corridor(trial, base, arrays, dx, style):
                        baseline = trial
                        break
                baseline_width = np.min(_confine_widths(
                    baseline, width, water, arrays["elevation_m"], dx, style,
                ))
            for local_scale in (1.0, 0.5, 0.25, 0.0):
                scale = local_scale * global_scale
                xy = (
                    baseline + scale * normal * offset[:, None] if style.floodplain_widths
                    else base + scale * (smooth - base + normal * offset[:, None])
                )
                if _fits_corridor(xy, base, arrays, dx, style):
                    if style.floodplain_widths and np.min(_confine_widths(
                        xy, width, water, arrays["elevation_m"], dx, style,
                    )) < baseline_width - 0.001:
                        continue
                    break
            constrained += scale < global_scale
            reaches.append({
                "id": index, "start_node": int(nodes[0]), "end_node": int(nodes[-1]),
                "xy": xy, "base_xy": base, "width": width, "depth": depth, "water": water,
                "smooth_xy": (
                    baseline if style.floodplain_widths else base + scale * (smooth - base)
                ),
                "meander_scale": scale, "upstream_area_m2": float(area[nodes[-2]]),
                "start_lake_id": int(ids[nodes[0]]), "end_lake_id": int(ids[nodes[-1]]),
            })
        local_constraints = 0
        if style.floodplain_widths:
            local_constraints = _place_meanders(reaches, arrays, dx, style)
        if not _intersects(reaches):
            confluences = _round_confluences(reaches, arrays, dx, style)
            for r in reaches:
                xy, width, water = r["xy"], r["width"], r["water"]
                tangent = np.gradient(xy, axis=0)
                tangent /= np.maximum(np.linalg.norm(tangent, axis=1)[:, None], 1e-12)
                normal = np.column_stack((-tangent[:, 1], tangent[:, 0]))
                requested_width = width.copy()
                if style.floodplain_widths:
                    width = _confine_widths(
                        xy, width, water, arrays["elevation_m"], dx, style,
                    )
                else:
                    for _ in range(12):
                        left = _sample(arrays["elevation_m"], xy + normal * width[:, None] / 2, dx)
                        right = _sample(arrays["elevation_m"], xy - normal * width[:, None] / 2, dx)
                        confined = np.maximum(left, right) > (
                            water + style.bank_freeboard_m + style.valley_rise_m
                        )
                        width = np.where(
                            confined, np.maximum(4 * style.spacing_m, width * 0.8), width,
                        )
                arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
                curvature = np.gradient(np.unwrap(np.arctan2(tangent[:, 1], tangent[:, 0])), arc)
                if style.floodplain_widths:
                    curvature = gaussian_filter1d(
                        curvature, max(1.0, float(np.mean(width) / np.mean(np.diff(arc)))),
                        mode="nearest",
                    )
                r["width"] = width
                r["bend"] = np.clip(curvature * width, -1, 1) * _anchor_envelope(
                    arc, width, bool(style.floodplain_widths),
                )
                r["confined_points"] = int(np.count_nonzero(width < requested_width - 1e-8))
            if style.lake_mouth_widths:
                _join_widths(reaches, style)
                for r in reaches:
                    if r["end_lake_id"] < 0:
                        continue
                    remaining = np.r_[np.cumsum(np.linalg.norm(
                        np.diff(r["xy"], axis=0), axis=1,
                    )[::-1])[::-1], 0]
                    blend = np.clip(
                        1 - remaining / (style.lake_mouth_widths * r["width"][-1]), 0, 1,
                    )
                    compatible = np.clip(
                        1 - (r["water"] - r["water"][-1]) / (style.bank_freeboard_m / 4),
                        0, 1,
                    )
                    flare = blend**2 * (3 - 2 * blend) * compatible**2
                    requested = np.minimum(
                        style.maximum_width_m, r["width"] * (1 + 0.45 * flare),
                    )
                    available = _confine_widths(
                        r["xy"], requested, r["water"], arrays["elevation_m"], dx, style,
                    )
                    r["width"] = np.maximum(r["width"], available)
            _join_widths(reaches, style)
            return reaches, {
                "intersection_avoidance_scale": global_scale,
                "valley_constrained_reaches": constrained,
                "valley_confined_samples": sum(r["confined_points"] for r in reaches),
                "intersection_constrained_reaches": local_constraints,
                **confluences,
            }
    raise ValueError("Source channel graph has geometric crossings without shared junctions")


def _output_shape(shape: tuple[int, int], dx: float, style: RiverStyle) -> tuple[int, int]:
    ratio = dx / style.spacing_m
    if ratio < 1 or not math.isclose(ratio, round(ratio), rel_tol=0, abs_tol=1e-9):
        raise ValueError("Output spacing must divide the regional spacing exactly")
    shape = tuple((n - 1) * round(ratio) + 1 for n in shape)
    if math.prod(shape) > 16_000_000:
        raise ValueError(
            "Procedural output exceeds the 16-million-node limit; select coarser spacing"
        )
    return shape


def _shape(arrays: dict, reaches: list[dict], dx: float, style: RiverStyle) -> dict:
    shape = _output_shape(arrays["elevation_m"].shape, dx, style)
    y, x = np.indices(shape, dtype=float)
    xy = np.column_stack((x.ravel(), y.ravel())) * style.spacing_m
    source = _sample(arrays["elevation_m"], xy, dx).reshape(shape)
    lake_id = _sample(arrays["lake_id"], xy, dx, order=0).reshape(shape)
    optional_fields = {}
    if "wetland_candidate_weight" in arrays:
        optional_fields["wetland_candidate_weight"] = _sample(
            arrays["wetland_candidate_weight"], xy, dx,
        ).reshape(shape)
    del x, y, xy
    core = np.full(shape, np.inf)
    bank = source.copy()
    bank_weight = np.zeros(shape)
    floodplain = np.zeros(shape)
    bar = np.zeros(shape)
    stage = source.copy()
    for reach in reaches:
        points = reach["xy"]
        if style.floodplain_widths:
            arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
            slopes = np.abs(np.gradient(reach["water"], arc))
        for i in range(len(points) - 1):
            a, b = points[i:i + 2]
            vector = b - a
            length = np.linalg.norm(vector)
            radius = max(reach["width"][i:i + 2]) * max(1, style.floodplain_widths)
            lo = np.maximum(np.floor((np.minimum(a, b) - radius) / style.spacing_m).astype(int), 0)
            hi = np.minimum(
                np.ceil((np.maximum(a, b) + radius) / style.spacing_m).astype(int),
                np.array(shape[::-1]) - 1,
            )
            ys, xs = np.mgrid[lo[1]:hi[1] + 1, lo[0]:hi[0] + 1] * style.spacing_m
            delta = np.stack((xs - a[0], ys - a[1]), axis=-1)
            t = np.clip(delta @ vector / length**2, 0, 1)
            normal_delta = delta - t[..., None] * vector

            width, depth, water, bend = (
                reach[name][i] * (1 - t) + reach[name][i + 1] * t
                for name in ("width", "depth", "water", "bend")
            )
            r = np.linalg.norm(normal_delta, axis=-1) / (width / 2)
            signed = _cross(vector / length, normal_delta) / (width / 2)
            bars = (
                0.35 * depth * np.abs(bend)
                * np.exp(-((signed - np.sign(bend) * 0.55) / 0.25) ** 2)
                * np.maximum(0, 1 - r**2)
            )
            target = (
                water - depth + (depth + style.bank_freeboard_m) * r**2
                + 0.2 * depth * bend * signed + bars
            )
            if style.floodplain_widths:
                target = (
                    water - depth + (depth + style.bank_freeboard_m) * r**2
                    + 0.35 * depth * bend * signed * np.maximum(0, 1 - r**2)
                )
                bar_weight = (
                    np.minimum(1, 3 * np.abs(bend))
                    * (r <= 1)
                )
                attachment = np.clip((signed * np.sign(bend) - 0.15) / 0.45, 0, 1)
                bar_weight *= attachment**2 * (3 - 2 * attachment)
                bars = np.maximum(water + 0.2 * style.bank_freeboard_m - target, 0) * bar_weight
                target += bars
            patch = np.s_[lo[1]:hi[1] + 1, lo[0]:hi[0] + 1]
            dry_lake = lake_id[patch] < 0
            selected = (r <= 1) & dry_lake & (target < core[patch])
            core[patch][selected] = target[selected]
            stage[patch][selected] = water[selected]
            bar[patch][selected] = bars[selected]
            weight = np.clip(2 - r, 0, 1)
            weight = weight**2 * (3 - 2 * weight)
            if style.floodplain_widths:
                slope = slopes[i] * (1 - t) + slopes[i + 1] * t
                flatness = 1 / (1 + (slope / 0.01) ** 2)
                extent = width * (1 + (style.floodplain_widths - 1) * flatness)
                distance = np.linalg.norm(normal_delta, axis=-1)
                blend = np.clip((extent - distance) / (extent - width / 2), 0, 1)
                weight = blend**2 * (3 - 2 * blend)
                shelf = (
                    water + style.bank_freeboard_m
                    + style.floodplain_relief_m
                    * (np.maximum(distance - width / 2, 0) / (extent - width / 2)) ** 2
                )
                grading = np.maximum(shelf - source[patch], -style.valley_rise_m)
                candidate = source[patch] + weight * grading
                # Overlapping corridors must not switch abruptly between different shelves.
                combined = np.where(
                    (bank[patch] < source[patch]) | (candidate < source[patch]),
                    np.minimum(bank[patch], candidate), np.maximum(bank[patch], candidate),
                )
                bank[patch][dry_lake] = combined[dry_lake]
                bank_weight[patch] = np.maximum(bank_weight[patch], weight * dry_lake)
                floodplain[patch] = np.maximum(floodplain[patch], weight * dry_lake)
                continue
            selected = dry_lake & (weight > bank_weight[patch])
            bank[patch][selected] = (
                source[patch] + weight * np.maximum(
                    water + style.bank_freeboard_m - source[patch], 0,
                )
            )[selected]
            bank_weight[patch][selected] = weight[selected]
    channel = np.isfinite(core)
    bed = np.where(channel, core, bank)
    for reach in reaches:
        strength = reach.get("confluence_strength", 0)
        if strength <= 0:
            continue
        center, width = reach["xy"][0], reach["width"][0]
        lo = np.maximum(np.floor((center - 2 * width) / style.spacing_m).astype(int), 0)
        hi = np.minimum(
            np.ceil((center + 2 * width) / style.spacing_m).astype(int), np.array(shape[::-1]) - 1,
        )
        patch = np.s_[lo[1]:hi[1] + 1, lo[0]:hi[0] + 1]
        ys, xs = np.mgrid[lo[1]:hi[1] + 1, lo[0]:hi[0] + 1] * style.spacing_m
        radius = np.hypot(xs - center[0], ys - center[1]) / (2 * width)
        weight = strength * np.maximum(0, 1 - radius**2) ** 2 * (lake_id[patch] < 0)
        sigma = width / (4 * style.spacing_m)
        delta = source[patch] - bed[patch]
        smoothed = gaussian_filter(delta, sigma, mode="nearest")
        known = channel[patch].astype(float)
        support = gaussian_filter(known, sigma, mode="nearest")
        supported = support > 1e-12
        guide = np.divide(
            gaussian_filter(stage[patch] * known, sigma, mode="nearest"),
            support, out=np.zeros_like(support), where=supported,
        )
        bed[patch] = source[patch] - ((1 - weight) * delta + weight * smoothed)
        bar[patch] = (1 - weight) * bar[patch] + weight * gaussian_filter(
            bar[patch], sigma, mode="nearest",
        )
        bank_weight[patch] = np.maximum(bank_weight[patch], weight)
        added = (weight > 0) & (bed[patch] < source[patch]) & ~channel[patch] & supported
        if style.floodplain_widths:
            added &= bed[patch] < guide
        stage[patch][added] = guide[added]
        channel[patch] |= added
    if style.lake_mouth_widths:
        mouth_weight = np.zeros(shape)
        for reach in reaches:
            lake = reach["end_lake_id"]
            if lake < 0:
                continue
            center, width = reach["xy"][-1], reach["width"][-1]
            radius = 2 * width
            lo = np.maximum(np.floor((center - radius) / style.spacing_m).astype(int), 0)
            hi = np.minimum(
                np.ceil((center + radius) / style.spacing_m).astype(int),
                np.array(shape[::-1]) - 1,
            )
            patch = np.s_[lo[1]:hi[1] + 1, lo[0]:hi[0] + 1]
            ys, xs = np.mgrid[lo[1]:hi[1] + 1, lo[0]:hi[0] + 1] * style.spacing_m
            delta = np.stack((xs - center[0], ys - center[1]), axis=-1)
            distance = np.linalg.norm(delta, axis=-1)
            lake_nodes = (lake_id[patch] == lake) & (distance < radius)
            direction = np.sum(
                delta * (lake_nodes * np.maximum(0, 1 - distance / radius))[..., None],
                axis=(0, 1),
            )
            if np.linalg.norm(direction) < 1e-8:
                raise ValueError(f"No lake interior near mouth of reach {reach['id']}")
            direction /= np.linalg.norm(direction)
            along = delta @ direction
            across = np.abs(_cross(direction, delta))
            q = np.clip(along / radius, 0, 1)
            lateral = across / (width / 2 * (1 + 0.35 * q))
            weight = np.maximum(0, 1 - q)**2 * np.maximum(0, 1 - lateral**2)**2
            rear = np.clip(1 + along / width, 0, 1)
            weight *= lake_nodes * rear**2 * (3 - 2 * rear)
            target = reach["water"][-1] - reach["depth"][-1] * weight
            bed[patch] = np.minimum(bed[patch], np.where(weight > 0, target, bed[patch]))
            mouth_weight[patch] = np.maximum(mouth_weight[patch], weight)
    for lake in np.unique(lake_id[lake_id >= 0]):
        mask = lake_id == lake
        stage[mask] = float(arrays["lake_water_elevation_m"][arrays["lake_id"] == lake][0])
    wet = (channel | (lake_id >= 0)) & (stage > bed)
    water = np.where(wet, stage, bed)
    return {
        "source_elevation_m": source, "elevation_m": bed,
        "water_elevation_m": water, "water_depth_m": water - bed,
        "channel_mask": channel.astype(np.uint8), "lake_id": lake_id.astype("<i8"),
        "point_bar_height_m": bar, "bank_blend_weight": bank_weight,
        "floodplain_blend_weight": np.where(channel | (lake_id >= 0), 0, floodplain),
        **({"lake_mouth_blend_weight": mouth_weight} if style.lake_mouth_widths else {}),
        **optional_fields,
    }


def _preview(arrays: dict, reaches: list[dict], spacing: float, output: Path,
             *, floodplain_widths: float = 0) -> None:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.colors import LightSource
    from matplotlib.figure import Figure

    figure = Figure(figsize=(13, 7), layout="constrained")
    FigureCanvasAgg(figure)
    terrain, changes = figure.subplots(1, 2)
    shape = arrays["elevation_m"].shape
    extent = (-spacing / 2, (shape[1] - 0.5) * spacing,
              -spacing / 2, (shape[0] - 0.5) * spacing)
    stride = max(1, math.ceil(max(shape) / 1200))
    bed = arrays["elevation_m"][::stride, ::stride]
    shade = LightSource(315, 40).hillshade(
        bed, vert_exag=3, dx=spacing * stride, dy=spacing * stride,
    )
    terrain.imshow(bed, origin="lower", extent=extent, cmap="terrain")
    terrain.imshow(shade, origin="lower", extent=extent, cmap="gray", alpha=0.3)
    wet = arrays["water_depth_m"][::stride, ::stride]
    terrain.imshow(np.ma.masked_where(wet <= 0, wet), origin="lower", extent=extent,
                   cmap="Blues", vmin=0, vmax=3)
    change = arrays["elevation_m"] - arrays["source_elevation_m"]
    limit = max(float(np.max(np.abs(change))), 0.01)
    image = changes.imshow(change[::stride, ::stride], origin="lower", extent=extent,
                           cmap="RdBu", vmin=-limit, vmax=limit)
    figure.colorbar(image, ax=changes, label="Procedural cut / fill (m)")
    for reach in reaches:
        changes.plot(*reach["xy"].T, color="black", linewidth=0.3, alpha=0.5)
    terrain.set_title("Procedural river terrain and prescribed water guide")
    changes.set_title("Changes from regional terrain; not simulated erosion")
    for axis in (terrain, changes):
        axis.set(xlabel="x (m)", ylabel="y (m)", aspect="equal")
    figure.savefig(output, dpi=150)
    detail = max(reaches, key=lambda r: float(np.max(np.abs(r["bend"]) * r["width"])))
    index = int(np.argmax(np.abs(detail["bend"]) * detail["width"]))
    if floodplain_widths:
        detail = max(reaches, key=lambda r: float(np.max(np.linalg.norm(
            r["xy"] - r["base_xy"], axis=1,
        ))))
        index = int(np.argmax(np.linalg.norm(detail["xy"] - detail["base_xy"], axis=1)))
    center, width = detail["xy"][index], detail["width"][index]
    radius = max(60, width * 5)
    lo = np.maximum(np.floor((center - radius) / spacing).astype(int), 0)
    hi = np.minimum(np.ceil((center + radius) / spacing).astype(int), np.array(shape[::-1]) - 1)
    patch = np.s_[lo[1]:hi[1] + 1, lo[0]:hi[0] + 1]
    figure = Figure(figsize=(12, 5), layout="constrained")
    FigureCanvasAgg(figure)
    plan, section = figure.subplots(1, 2)
    image = plan.imshow(
        arrays["elevation_m"][patch], origin="lower", cmap="terrain",
        extent=((lo[0] - 0.5) * spacing, (hi[0] + 0.5) * spacing,
                (lo[1] - 0.5) * spacing, (hi[1] + 0.5) * spacing),
    )
    figure.colorbar(image, ax=plan, label="Terrain elevation (m)")
    if floodplain_widths:
        wet = arrays["water_depth_m"][patch]
        plan.imshow(
            np.ma.masked_where(wet <= 0, wet), origin="lower", cmap="Blues", vmin=0, vmax=3,
            extent=((lo[0] - 0.5) * spacing, (hi[0] + 0.5) * spacing,
                    (lo[1] - 0.5) * spacing, (hi[1] + 0.5) * spacing),
        )
    for r in reaches:
        plan.plot(*r["xy"].T, color="royalblue", linewidth=1)
    tangent = (
        detail["xy"][min(index + 1, len(detail["xy"]) - 1)]
        - detail["xy"][max(0, index - 1)]
    )
    normal = np.array([-tangent[1], tangent[0]]) / np.linalg.norm(tangent)
    distance = np.linspace(-width, width, 301) * max(1, floodplain_widths)
    xy = center + normal * distance[:, None]
    bed = _sample(arrays["elevation_m"], xy, spacing)
    stage = detail["water"][index]
    section.plot(distance, bed, color="saddlebrown", label="Shaped bed / banks")
    section.plot(distance, _sample(arrays["source_elevation_m"], xy, spacing),
                 "--", color="0.5", label="Source terrain")
    section.fill_between(distance, bed, stage, where=bed < stage, color="skyblue", alpha=0.6)
    section.axhline(stage, color="royalblue", linewidth=0.8, label="Prescribed water guide")
    plan.plot(*xy.T, "--", color="black", linewidth=0.8)
    plan.set(xlim=(lo[0] * spacing, hi[0] * spacing),
             ylim=(lo[1] * spacing, hi[1] * spacing), aspect="equal",
             xlabel="x (m)", ylabel="y (m)", title="Selected bend; dashed cross-section")
    section.set(xlabel="Offset, positive toward left bank (m)", ylabel="Elevation (m)",
                title="Curvature-guided asymmetric cross-section")
    section.legend(fontsize=8)
    section.grid(alpha=0.2)
    figure.suptitle("Procedural detail, not a hydraulic prediction")
    figure.savefig(output.with_name("detail.png"), dpi=150)


def _preview_confluence(arrays: dict, reaches: list[dict], diagnostics: dict,
                        spacing: float, output: Path) -> None:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    record = max(diagnostics["confluences"], key=lambda r: r["width_m"] * max(
        np.array(r["before_angles_deg"]) - r["after_angles_deg"],
    ))
    center = np.array(record["xy_m"])
    radius = max(40, record["width_m"] * 3)
    lo = np.maximum(np.floor((center - radius) / spacing).astype(int), 0)
    hi = np.minimum(
        np.ceil((center + radius) / spacing).astype(int),
        np.array(arrays["elevation_m"].shape[::-1]) - 1,
    )
    figure = Figure(figsize=(12, 5), layout="constrained")
    FigureCanvasAgg(figure)
    geometry, terrain = figure.subplots(1, 2)
    patch = np.s_[lo[1]:hi[1] + 1, lo[0]:hi[0] + 1]
    extent = ((lo[0] - 0.5) * spacing, (hi[0] + 0.5) * spacing,
              (lo[1] - 0.5) * spacing, (hi[1] + 0.5) * spacing)
    terrain.imshow(arrays["elevation_m"][patch], origin="lower", extent=extent, cmap="terrain")
    depth = arrays["water_depth_m"][patch]
    terrain.imshow(np.ma.masked_where(depth <= 0, depth), origin="lower", extent=extent,
                   cmap="Blues", vmin=0, vmax=3)
    for i, r in enumerate(reaches):
        geometry.plot(*r["unblended_xy"].T, "--", color="0.5", linewidth=1.5,
                      label="Before: independent reaches" if i == 0 else None)
        geometry.plot(*r["xy"].T, color="royalblue", linewidth=1.5,
                      label="After: coordinated approaches" if i == 0 else None)
    for axis in (geometry, terrain):
        axis.set(xlim=(lo[0] * spacing, hi[0] * spacing),
                 ylim=(lo[1] * spacing, hi[1] * spacing), aspect="equal",
                 xlabel="x (m)", ylabel="y (m)")
    index = int(np.argmax(record["before_angles_deg"]))
    geometry.set_title(
        f"Entry angle: {record['before_angles_deg'][index]:.1f}"
        f" -> {record['after_angles_deg'][index]:.1f} degrees"
    )
    geometry.legend(fontsize=8)
    geometry.grid(alpha=0.2)
    terrain.set_title("Updated terrain and prescribed water guide")
    figure.suptitle("Coordinated confluence shaping; procedural, not simulated flow")
    figure.savefig(output, dpi=150)


def generate_rivers(source: Path, style: RiverStyle, output: Path) -> dict:
    output = output.resolve()
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    manifest, regional, lakes, payload = _load(source)
    dx = manifest["coordinates"]["spacing_m"]
    _output_shape(regional["elevation_m"].shape, dx, style)
    reaches, diagnostics = _paths(regional, lakes, dx, style)
    arrays = _shape(regional, reaches, dx, style)
    if any(not np.isfinite(a).all() for a in arrays.values()):
        raise RuntimeError("Nonfinite procedural terrain or water guide")
    for reach in reaches:
        if np.any(_sample(arrays["water_depth_m"], reach["xy"], style.spacing_m) <= 0):
            raise RuntimeError(f"Dry gap along procedural reach {reach['id']}")
    if style.floodplain_widths:
        components, count = label(arrays["water_depth_m"] > 0, np.ones((3, 3), dtype=int))
        connected = set(np.unique(components[arrays["lake_id"] >= 0])) - {0}
        for reach in reaches:
            nodes = np.rint(reach["xy"] / style.spacing_m).astype(int)
            connected.update(components[nodes[:, 1], nodes[:, 0]])
        orphaned = set(range(1, count + 1)) - connected
        if orphaned:
            raise RuntimeError(f"River shaping created {len(orphaned)} unconnected wet patches")
        diagnostics["wet_network_components"] = count
    change = arrays["elevation_m"] - arrays["source_elevation_m"]
    weights = np.ones(change.shape)
    weights[[0, -1], :] *= 0.5
    weights[:, [0, -1]] *= 0.5
    diagnostics.update({
        "reach_count": len(reaches),
        "channel_nodes": int(np.count_nonzero(arrays["channel_mask"])),
        "wet_river_nodes": int(np.count_nonzero(
            (arrays["water_depth_m"] > 0) & (arrays["lake_id"] < 0),
        )),
        "maximum_cut_m": float(max(0, -change.min())),
        "maximum_fill_m": float(max(0, change.max())),
        "graded_floodplain_area_m2": float(np.sum(
            weights * (arrays["floodplain_blend_weight"] > 0),
        ) * style.spacing_m**2),
        "exposed_point_bar_area_m2": float(np.sum(weights * (
            (arrays["point_bar_height_m"] > 0.05) & (arrays["water_depth_m"] == 0)
            & (arrays["channel_mask"] > 0) & (arrays["lake_id"] < 0)
        )) * style.spacing_m**2),
        "excavated_bulk_volume_m3": float(
            np.sum(np.maximum(-change, 0) * weights) * style.spacing_m**2,
        ),
        "placed_bulk_volume_m3": float(
            np.sum(np.maximum(change, 0) * weights) * style.spacing_m**2,
        ),
    })
    if style.lake_mouth_widths:
        lake_cut = np.where(arrays["lake_id"] >= 0, np.maximum(-change, 0), 0)
        diagnostics.update({
            "lake_mouth_count": sum(r["end_lake_id"] >= 0 for r in reaches),
            "lake_apron_cut_area_m2": float(np.sum(weights * (lake_cut > 0)) * style.spacing_m**2),
            "lake_apron_cut_volume_m3": float(np.sum(weights * lake_cut) * style.spacing_m**2),
            "maximum_lake_apron_cut_m": float(lake_cut.max()),
        })
    starts = {r["start_node"]: r["id"] for r in reaches}
    features = []
    for r in reaches:
        tangent = np.gradient(r["xy"], axis=0)
        tangent /= np.linalg.norm(tangent, axis=1)[:, None]
        normal = np.column_stack((-tangent[:, 1], tangent[:, 0]))
        features.append({
            "id": r["id"], "source_start_node": r["start_node"],
            "source_end_node": r["end_node"],
            "downstream_reach": starts.get(r["end_node"], -1),
            "start_lake_id": r["start_lake_id"], "end_lake_id": r["end_lake_id"],
            "meander_scale": r["meander_scale"], "points_xy_m": r["xy"].tolist(),
            "water_elevation_m": r["water"].tolist(),
            "width_m": r["width"].tolist(), "nominal_depth_m": r["depth"].tolist(),
            "left_bank_xy_m": (r["xy"] + normal * r["width"][:, None] / 2).tolist(),
            "right_bank_xy_m": (r["xy"] - normal * r["width"][:, None] / 2).tolist(),
        })
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output.name}-", dir=output.parent) as temp:
        staging = Path(temp) / "bundle"
        staging.mkdir()
        np.savez_compressed(staging / "fields.npz", **{
            name: array.astype("<f8" if array.dtype.kind == "f" else array.dtype)
            for name, array in arrays.items()
        })
        (staging / "rivers.json").write_text(
            json.dumps(features, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        (staging / "lakes.json").write_text(
            json.dumps(lakes, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        _preview(
            arrays, reaches, style.spacing_m, staging / "preview.png",
            floodplain_widths=style.floodplain_widths,
        )
        if diagnostics["confluence_count"]:
            _preview_confluence(
                arrays, reaches, diagnostics, style.spacing_m, staging / "confluence.png",
            )
        report = {
            "schema_version": 1, "bundle_type": "procedural_rivers",
            "validation_status": "procedural_not_physically_validated",
            "model": "Terrain-constrained drainage graph shaping with curvature-guided bars",
            "style": asdict(style), "diagnostics": diagnostics,
            "source_manifest_sha256": hashlib.sha256(payload).hexdigest(),
            "source_files_sha256": {
                name: manifest["sha256"][name] for name in ("fields.npz", "lakes.json")
            },
            "coordinates": {
                **manifest["coordinates"], "spacing_m": style.spacing_m,
                "shape_yx": list(change.shape),
                "no_data": "none; lake_id=-1 outside lakes; dry water_elevation_m=bed",
            },
            "fields": {
                name: {"shape": list(a.shape), "dtype": a.dtype.str} for name, a in arrays.items()
            },
            "limitations": [
                "Procedural geometry, not fluid dynamics, erosion or sediment transport.",
                "Width/depth scaling and water guides are design rules, not predicted hydraulics.",
                "No simulated time, discharge conservation, bank migration or material budget.",
                "Cut/fill is geometric bulk volume; imported/removed material is unconstrained.",
                "Regional drainage anchors and lake stages are preserved; lake beds are "
                "unchanged except for opt-in, bounded inlet aprons.",
                "Lake storage/outflow metadata describes the source snapshot, not a new replay.",
                "Unintended centerline crossings are rejected; bank envelopes can merge.",
                "Confluence rounding is terrain-constrained, not a universal acute-angle rule.",
                "Optional floodplains and bank-attached bars are design surfaces, "
                "not flood simulation.",
                "Godot preview export is separate; "
                "no game integration or coastal/wetland archetypes.",
            ],
            "sha256": {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(staging.iterdir())
            },
        }
        (staging / "manifest.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8",
        )
        staging.rename(output)
    return report
