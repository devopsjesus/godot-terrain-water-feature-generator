"""One-way Landlab tributary evolution toward a fixed model-generated main river."""

import numpy as np
from scipy.ndimage import gaussian_filter1d, map_coordinates
from scipy.spatial import cKDTree


def _cross(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


def _intersects(reaches: list[dict]) -> bool:
    """Return whether any reaches meet anywhere other than a shared end node."""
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


def _projection(point, xy):
    vectors = np.diff(xy, axis=0)
    fraction = np.clip(
        np.sum((point - xy[:-1]) * vectors, axis=1) / np.sum(vectors**2, axis=1), 0, 1,
    )
    nearest = xy[:-1] + fraction[:, None] * vectors
    index = np.argmin(np.linalg.norm(nearest - point, axis=1))
    return index + fraction[index], nearest[index]


def _paths(receiver, area, core, fixed, xy, z, river, threshold):
    selected = core & (area >= threshold)
    donors = np.bincount(receiver[selected], minlength=len(receiver))
    anchors = selected & (donors != 1)
    roots = np.unique(receiver[selected & fixed[receiver]])
    if not len(roots):
        raise RuntimeError("Model drainage produced no tributaries above the area threshold")
    joins = {int(node): _projection(xy[node], river[:, :2]) for node in roots}
    ordered = sorted(joins, key=lambda node: joins[node][0])
    if any(joins[b][0] - joins[a][0] < 1e-7
           for a, b in zip(ordered[:-1], ordered[1:], strict=True)):
        raise RuntimeError("Distinct tributary outlets project onto the same main-river location")
    features = []
    endpoints = [(-1, 0.0, river[0, :2])] + [
        (node, joins[node][0], joins[node][1]) for node in ordered
    ] + [(-2, float(len(river) - 1), river[-1, :2])]
    for (start, a, point_a), (end, b, point_b) in zip(
        endpoints[:-1], endpoints[1:], strict=True,
    ):
        indices = np.arange(len(river))
        interior = river[(indices > a) & (indices < b), :2]
        points = np.vstack((point_a, interior, point_b))
        keep = np.r_[True, np.linalg.norm(np.diff(points, axis=0), axis=1) > 1e-8]
        features.append(_feature(start, end, points[keep], np.zeros(keep.sum()),
                                 np.full(keep.sum(), 40.0), np.full(keep.sum(), 1.2)))
    for start in np.flatnonzero(anchors):
        nodes = [int(start)]
        while True:
            target = int(receiver[nodes[-1]])
            if target == nodes[-1] or len(nodes) > len(receiver):
                raise RuntimeError("Tributary drainage terminates in a pit or cycle")
            nodes.append(target)
            if fixed[target] or anchors[target]:
                break
            if not selected[target]:
                raise RuntimeError("Tributary lost contributing area downstream")
        points = xy[nodes].copy()
        levels = z[nodes].copy()
        if nodes[-1] in joins:
            points[-1] = joins[nodes[-1]][1]
            levels[-1] = 0.0
        if len(points) > 3:
            points[1:-1] = gaussian_filter1d(points, 1, axis=0, mode="nearest")[1:-1]
        widths = np.clip(10 * (area[nodes] / threshold)**0.3, 10, 22)
        depths = np.clip(0.5 * (area[nodes] / threshold)**0.2, 0.5, 1.0)
        if nodes[-1] in joins:
            arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
            blend = np.clip(1 - (arc[-1] - arc) / 80, 0, 1)
            depths += (1.2 - depths) * blend
        features.append(_feature(nodes[0], nodes[-1], points, levels, widths, depths))
    starts = {f["source_start_node"]: index for index, f in enumerate(features)}
    for index, feature in enumerate(features):
        feature["id"] = index
        feature["downstream_reach"] = starts.get(feature["source_end_node"], -1)
    if _intersects([{
        "xy": np.asarray(f["points_xy_m"]), "start_node": f["source_start_node"],
        "end_node": f["source_end_node"],
    } for f in features]):
        raise RuntimeError("Smoothed model tributaries cross another reach away from a junction")
    return features, len(roots)


def _feature(start, end, xy, levels, widths, depths):
    if np.any(np.diff(levels) > 1e-7):
        raise RuntimeError("Uphill tributary water guide after terrain conditioning")
    return {
        "source_start_node": int(start), "source_end_node": int(end),
        "start_lake_id": -1, "end_lake_id": -1,
        "points_xy_m": xy.tolist(), "water_elevation_m": levels.tolist(),
        "width_m": widths.tolist(), "nominal_depth_m": depths.tolist(),
    }


def evolve_tributaries(river, seed, output_spacing, size=4000.0):
    from landlab import RasterModelGrid
    from landlab.components import (
        FastscapeEroder,
        FlowAccumulator,
        LinearDiffuser,
        SinkFillerBarnes,
    )
    from PIL import Image, ImageDraw

    spacing = 16.0
    side = round(size / spacing) + 1
    grid = RasterModelGrid((side, side), xy_spacing=spacing)
    grid.set_closed_boundaries_at_grid_edges(True, True, True, True)
    image = Image.new("L", (side, side))
    ImageDraw.Draw(image).line([
        tuple(point) for point in np.rint(river[:, :2] / spacing).astype(int)
    ], fill=1)
    fixed = np.asarray(image).ravel() > 0
    grid.status_at_node[fixed] = grid.BC_NODE_IS_FIXED_VALUE
    z = grid.add_field(
        "topographic__elevation", np.random.default_rng(seed).uniform(0, 0.1, side * side),
    )
    z[fixed] = 0
    initial = z.copy()
    flow = FlowAccumulator(
        grid, flow_director="D8", depression_finder="DepressionFinderAndRouter",
    )
    erosion = FastscapeEroder(grid, K_sp=0.0005, m_sp=0.45, n_sp=1)
    diffusion = LinearDiffuser(grid, linear_diffusivity=0.02)
    for _ in range(300):
        z[grid.core_nodes] += 0.2
        flow.run_one_step()
        erosion.run_one_step(2000)
        diffusion.run_one_step(2000)
        if not np.isfinite(z).all() or np.any(z[fixed] != 0):
            raise RuntimeError("Invalid tributary evolution or drifting main-river base level")
    evolved = z.copy()
    SinkFillerBarnes(grid, method="D8", fill_flat=False).run_one_step()
    FlowAccumulator(grid, flow_director="D8").run_one_step()
    receiver = grid.at_node["flow__receiver_node"].copy()
    area = grid.at_node["drainage_area"].copy()
    core = grid.status_at_node == grid.BC_NODE_IS_CORE
    if np.any(core & (receiver == np.arange(len(receiver)))):
        raise RuntimeError("Conditioned tributary terrain retains an internal drainage sink")
    if np.any(core & (z[receiver] > z + 1e-7)):
        raise RuntimeError("Conditioned drainage still has uphill receiver links")
    xy = np.column_stack((grid.x_of_node, grid.y_of_node))
    features, roots = _paths(receiver, area, core, fixed, xy, z, river, 250000)
    # Closed edge nodes are not evolved; repeat the nearest evolved row/column for export.
    surface = z.reshape(side, side).copy()
    surface[[0, -1], :] = surface[[1, -2], :]
    surface[:, [0, -1]] = surface[:, [1, -2]]
    out_side = round(size / output_spacing) + 1
    y, x = np.indices((out_side, out_side), dtype=float) * output_spacing / spacing
    bed = map_coordinates(surface, (y, x), order=1, mode="nearest")
    fields = {
        "initial_elevation_m": initial.reshape(side, side),
        "evolved_elevation_m": evolved.reshape(side, side),
        "conditioned_elevation_m": z.reshape(side, side).copy(),
        "drainage_area_m2": area.reshape(side, side),
        "receiver": receiver.reshape(side, side), "fixed_main_river": fixed.reshape(side, side),
    }
    diagnostics = {
        "tributary_outlets": roots, "tributary_reaches": len(features) - roots - 1,
        "regional_spacing_m": spacing, "evolution_years": 600000,
        "channel_area_threshold_m2": 250000,
        "maximum_depression_fill_m": float(np.max(z - evolved)),
        "depression_fill_volume_m3": float(np.sum(z - evolved) * spacing**2),
        "maximum_regional_relief_m": float(z.max() - z.min()),
        "uphill_receiver_edges": 0,
    }
    return bed, features, fields, diagnostics


def carve_tributaries(bed, features, spacing):
    samples, levels, widths, depths = [], [], [], []
    for feature in features:
        if feature["source_start_node"] < 0 or np.all(
            np.asarray(feature["water_elevation_m"]) == 0,
        ):
            continue
        xy = np.asarray(feature["points_xy_m"])
        arc = np.r_[0, np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
        target = np.linspace(0, arc[-1], max(2, int(np.ceil(arc[-1] / spacing)) + 1))
        samples.append(np.column_stack([np.interp(target, arc, xy[:, i]) for i in (0, 1)]))
        for result, key in ((levels, "water_elevation_m"), (widths, "width_m"),
                            (depths, "nominal_depth_m")):
            result.append(np.interp(target, arc, feature[key]))
    if not samples:
        raise RuntimeError("No model tributaries available to carve")
    tree = cKDTree(np.concatenate(samples))
    levels, widths, depths = map(np.concatenate, (levels, widths, depths))
    water = bed.copy()
    active = np.zeros(bed.shape, dtype=bool)
    for row in range(0, len(bed), 64):
        y, x = np.indices(bed[row:row + 64].shape)
        distance, nearest = tree.query(np.column_stack(
            (x.ravel() * spacing, (y.ravel() + row) * spacing),
        ))
        stage, width, depth = levels[nearest], widths[nearest], depths[nearest]
        inside = distance < width / 2
        profile = stage - depth * (1 - (2 * distance / width)**2)
        patch = bed[row:row + 64]
        patch.ravel()[:] = np.where(inside, np.minimum(patch.ravel(), profile), patch.ravel())
        water[row:row + 64] = np.where(inside.reshape(patch.shape),
                                       stage.reshape(patch.shape), patch)
        active[row:row + 64] = inside.reshape(patch.shape)
    return water, active


def network_water_fields(bed, water, features, spacing):
    from scipy.ndimage import label

    depth = np.maximum(water - bed, 0)
    _, count = label(depth > 0, np.ones((3, 3), dtype=int))
    if count != 1:
        raise RuntimeError(f"Expected a single connected wet network, found {count}")
    for feature in features:
        xy = np.asarray(feature["points_xy_m"])
        points = np.concatenate([
            a + np.linspace(0, 1, max(2, int(np.ceil(np.linalg.norm(b - a) / spacing)) + 1))[
                :, None
            ] * (b - a)
            for a, b in zip(xy[:-1], xy[1:], strict=True)
        ])
        sampled = map_coordinates(depth, points[:, ::-1].T / spacing, order=1, mode="nearest")
        if sampled.min() <= 0:
            raise RuntimeError(f"Dry gap along tributary network reach {feature['id']}")
    return {
        "elevation_m": bed, "water_depth_m": depth, "water_elevation_m": bed + depth,
        "lake_id": np.full(bed.shape, -1, dtype=np.int32),
    }


def preview_network(arrays, features, output):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.colors import LightSource
    from matplotlib.figure import Figure

    figure = Figure(figsize=(10, 8), layout="constrained")
    FigureCanvasAgg(figure)
    axis = figure.subplots()
    bed = arrays["elevation_m"]
    stride = max(1, len(bed) // 1000)
    reduced = bed[::stride, ::stride]
    axis.imshow(reduced, origin="lower", extent=[0, 4000, 0, 4000], cmap="terrain")
    axis.imshow(LightSource(315, 40).hillshade(reduced), origin="lower",
                extent=[0, 4000, 0, 4000], cmap="gray", alpha=0.25)
    for feature in features:
        points = np.asarray(feature["points_xy_m"])
        axis.plot(*points.T, color="royalblue", linewidth=1)
    axis.set(title="Model-derived tributaries and earlier main-river migration\n"
                   "One-way terrain/drainage coupling; no solved confluence hydraulics",
             xlabel="x (m)", ylabel="y (m)", aspect="equal")
    figure.savefig(output, dpi=150)
