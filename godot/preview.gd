extends Node3D

@export_global_dir var bundle_directory: String = ""

const RIVER_SCRIPT = preload("res://addons/waterways/river_manager.gd")
const TERRAIN_SHADER = preload("res://TerrainWaterPreview/terrain.gdshader")

var camera: Camera3D
var terrain: MTerrain
var status: Label
var speed: float = 80.0
var smoke: bool = false
var capture_path: String = ""
var heights: PackedFloat32Array
var manifest: Dictionary
var rivers: Array = []
var loaded_rivers: Array[Node3D] = []
var mouse_look_toggled: bool = false
var start_view: int = 1


func _ready() -> void:
	for argument in OS.get_cmdline_user_args():
		if argument.begins_with("--data="):
			bundle_directory = argument.trim_prefix("--data=")
		elif argument == "--smoke":
			smoke = true
		elif argument.begins_with("--capture="):
			capture_path = argument.trim_prefix("--capture=")
		elif argument.begins_with("--view="):
			start_view = int(argument.trim_prefix("--view="))
	_make_view()
	var rendered := DisplayServer.get_name() != "headless"
	if not rendered and not smoke:
		_fail("Interactive M Terrain preview requires a display; --smoke checks resources without rendering")
		return
	if bundle_directory.is_empty():
		_fail("Set bundle_directory in this scene or pass -- --data=<export directory>")
		return
	var json := JSON.new()
	var manifest_path := bundle_directory.path_join("manifest.json")
	if json.parse(FileAccess.get_file_as_string(manifest_path)) != OK:
		_fail("Cannot parse preview manifest: " + manifest_path)
		return
	if not json.data is Dictionary:
		_fail("Preview manifest must be a dictionary")
		return
	manifest = json.data
	if manifest.get("schema_version") != 1 or manifest.get("bundle_type") != "godot_terrain_water_preview":
		_fail("Unsupported Godot preview bundle")
		return
	for file in ["terrain.f32", "lake_vertices.f32", "lake_indices.u32", "rivers.json"]:
		var path := bundle_directory.path_join(file)
		if not FileAccess.file_exists(path) or FileAccess.get_sha256(path) != manifest.sha256.get(file):
			_fail("Preview checksum mismatch: " + path)
			return
	var shape := Vector2i(manifest.coordinates.shape_yx[1], manifest.coordinates.shape_yx[0])
	var raw := FileAccess.get_file_as_bytes(bundle_directory.path_join("terrain.f32"))
	if raw.size() != shape.x * shape.y * 4:
		_fail("Terrain byte count does not match manifest dimensions")
		return
	heights = raw.to_float32_array()
	var cache := "user://terrain-water-preview/v1/" + FileAccess.get_sha256(manifest_path)
	status.text = "Importing M Terrain regions..."
	await get_tree().process_frame
	if not await _make_regions(raw, shape, cache):
		return
	if rendered:
		_make_terrain(cache)
		print("TERRAIN_WATER_TERRAIN_READY")
	if json.parse(FileAccess.get_file_as_string(bundle_directory.path_join("rivers.json"))) != OK:
		_fail("Cannot parse river paths")
		return
	if not json.data is Array or json.data.size() != int(manifest.diagnostics.river_count):
		_fail("River count does not match manifest")
		return
	rivers = json.data
	for river in rivers:
		status.text = "Building Waterways reach %s / %s" % [loaded_rivers.size() + 1, rivers.size()]
		if not _make_river(river):
			return
		await get_tree().process_frame
	print("TERRAIN_WATER_RIVERS_READY")
	if not _close_river_ends():
		return
	if not _make_lake():
		return
	if rendered:
		for attempt in range(120):
			if _terrain_matches():
				break
			await get_tree().process_frame
			if attempt == 119:
				_fail("M Terrain heights do not match exported nodes within 1 mm")
				return
	status.text = (
		"Terrain preview | M Terrain + Waterways (unbaked flow/foam)\n"
		+ "Space toggles look; WASD move; Q/E down/up; Shift fast; wheel speed\n"
		+ "1 whole map | 2 from the outlet | 3 lake inlet | 4 on the river | Esc release mouse"
	)
	_focus(start_view)
	if rendered:
		print("TERRAIN_WATER_PREVIEW_OK rivers=%s lake_triangles=%s height_error_limit_m=0.001" % [
			loaded_rivers.size(), int(manifest.diagnostics.lake_index_count) / 3,
		])
	else:
		print("TERRAIN_WATER_DATA_SMOKE_OK regions_and_meshes_only; native terrain requires a display")
	if rendered and not smoke:
		terrain.chunks_update_loop_enabled = true
	if not capture_path.is_empty():
		if DisplayServer.get_name() == "headless":
			_fail("Screenshot capture requires a rendering display")
			return
		for frame in range(180):
			await RenderingServer.frame_post_draw
		var error := get_viewport().get_texture().get_image().save_png(capture_path)
		if error != OK:
			_fail("Screenshot save failed: " + error_string(error))
			return
		print("TERRAIN_WATER_CAPTURE_OK " + capture_path)
	if smoke or not capture_path.is_empty():
		if terrain != null:
			terrain.call("_finish_terrain")
		get_tree().quit()


func _make_regions(raw: PackedByteArray, shape: Vector2i, cache: String) -> bool:
	var size: int = manifest.m_terrain.tile_pixels
	var image := Image.create_from_data(shape.x, shape.y, false, Image.FORMAT_RF, raw)
	var error := DirAccess.make_dir_recursive_absolute(cache)
	if error != OK:
		_fail("Cannot create terrain cache: " + error_string(error))
		return false
	for y in range(shape.y / size):
		for x in range(shape.x / size):
			var path := cache.path_join("x%s_y%s.res" % [x, y])
			if not FileAccess.file_exists(path):
				var region := MResource.new()
				var tile := image.get_region(Rect2i(x * size, y * size, size, size))
				region.insert_heightmap_rf(tile.get_data(), 0.0001, false, 0)
				error = ResourceSaver.save(region, path)
				if error != OK:
					_fail("Cannot save M Terrain region: " + error_string(error))
					return false
			var loaded = load(path)
			if not loaded is MResource:
				_fail("Invalid M Terrain cache region: " + path)
				return false
			var actual: PackedFloat32Array = loaded.get_heightmap_rf(true).to_float32_array()
			if actual.size() != (size + 1) * (size + 1):
				_fail("M Terrain region has incorrect padded dimensions: " + path)
				return false
			for offset in [0, size - 1, size * (size - 1), size * size - 1, size * size / 2]:
				var expected: float = heights[(y * size + int(offset) / size) * shape.x + x * size + int(offset) % size]
				var actual_offset: int = (int(offset) / size) * (size + 1) + int(offset) % size
				if absf(actual[actual_offset] - expected) > 0.0001:
					_fail("M Terrain region height round-trip failed: " + path)
					return false
		await get_tree().process_frame
	var config := ConfigFile.new()
	config.set_value("heightmap", "accuracy", 0.0001)
	config.set_value("heightmap", "compress_qtq", false)
	config.set_value("heightmap", "file_compress", 0)
	error = config.save(cache.path_join(".save_config.ini"))
	if error != OK:
		_fail("Cannot save terrain cache settings: " + error_string(error))
		return false
	return true


func _make_terrain(cache: String) -> void:
	terrain = MTerrain.new()
	terrain.name = "GeneratedMTerrain"
	terrain.create = false
	terrain.dataDir = cache
	add_child(terrain)
	var settings: Dictionary = manifest.m_terrain
	terrain.max_h_scale = settings.max_h_scale
	terrain.min_h_scale = settings.min_h_scale
	terrain.quad_size_min = settings.quad_size_min
	terrain.region_quad_count = settings.region_quad_count
	terrain.terrain_quad_count = Vector2i(settings.terrain_quad_count_xy[0], settings.terrain_quad_count_xy[1])
	terrain.regions_visible = 64
	# The default limit of 1000 quads drops the far half of a 4 km map.
	terrain.max_quad_visible = terrain.terrain_quad_count.x * terrain.terrain_quad_count.y
	terrain.physics_update_loop_enabled = false
	terrain.chunks_update_loop_enabled = false
	var distances := PackedInt32Array()
	for level in range(int(settings.max_h_scale) - int(settings.min_h_scale)):
		distances.append(int(200 * pow(2.5, level)))
	terrain.lod_distance = distances
	var material := MTerrainMaterial.new()
	material.shader = TERRAIN_SHADER
	terrain.terrain_material = material
	terrain.set_custom_camera(camera)
	terrain.create_grid()


func _make_river(data: Dictionary) -> bool:
	var river: Node3D = RIVER_SCRIPT.new()
	river.name = "Reach_%s" % data.id
	var curve := Curve3D.new()
	curve.bake_interval = 0.1
	var widths: Array[float] = []
	for i in range(data.points_xyz_m.size()):
		var point: Array = data.points_xyz_m[i]
		curve.add_point(Vector3(point[0], point[1], point[2]))
		widths.append(float(data.full_width_m[i]) / 2.0)
	river.curve = curve
	river.widths = widths
	river.shape_step_length_divs = 8
	river.shape_step_width_divs = 2
	river.shape_smoothness = 0.5
	add_child(river)
	var vertices: PackedVector3Array = river.mesh_instance.mesh.surface_get_arrays(0)[Mesh.ARRAY_VERTEX]
	if vertices.size() < 3 or (vertices[1] - vertices[0]).cross(vertices[2] - vertices[0]).length() < 0.001:
		_fail("Waterways generated a degenerate mesh for reach %s" % data.id)
		return false
	if absf(vertices[0].distance_to(vertices[1]) * 2.0 - float(data.full_width_m[0])) > 0.01:
		_fail("Waterways mesh width does not match reach %s" % data.id)
		return false
	loaded_rivers.append(river)
	return true


func _half_plane(polygon: PackedVector2Array, a: Vector2, b: Vector2) -> PackedVector2Array:
	var result := PackedVector2Array()
	if polygon.is_empty():
		return result
	var previous := polygon[-1]
	var previous_distance := (b - a).cross(previous - a)
	for point in polygon:
		var distance := (b - a).cross(point - a)
		if (distance >= 0) != (previous_distance >= 0):
			result.append(previous.lerp(point, previous_distance / (previous_distance - distance)))
		if distance >= 0:
			result.append(point)
		previous = point
		previous_distance = distance
	return result


func _polygon_area(polygon: PackedVector2Array) -> float:
	var area := 0.0
	for i in range(1, polygon.size() - 1):
		area += (polygon[i] - polygon[0]).cross(polygon[i + 1] - polygon[0])
	return absf(area) / 2.0


func _subtract_triangle(polygon: PackedVector2Array, triangle: PackedVector2Array) -> Array[PackedVector2Array]:
	var result: Array[PackedVector2Array] = []
	var remainder := polygon
	var clip := triangle.duplicate()
	if (clip[1] - clip[0]).cross(clip[2] - clip[0]) < 0:
		clip.reverse()
	# Partition into convex pieces instead of producing polygons with holes.
	for i in range(3):
		var a := clip[i]
		var b := clip[(i + 1) % 3]
		var outside := _half_plane(remainder, b, a)
		if _polygon_area(outside) > 0.00001:
			result.append(outside)
		remainder = _half_plane(remainder, a, b)
		if remainder.size() < 3:
			break
	return result


func _close_river_ends() -> bool:
	var endpoints: Dictionary = {}
	var triangles: Array[PackedVector2Array] = []
	var bounds: Array[Rect2] = []
	for i in range(rivers.size()):
		var data: Dictionary = rivers[i]
		for end in [0, -1]:
			var lake: int = data.start_lake_id if end == 0 else data.end_lake_id
			if lake >= 0:
				continue
			var node: int = data.source_start_node if end == 0 else data.source_end_node
			if not endpoints.has(node) or end == 0:
				endpoints[node] = {"reach": i, "end": end}
		var arrays: Array = loaded_rivers[i].mesh_instance.mesh.surface_get_arrays(0)
		var vertices: PackedVector3Array = arrays[Mesh.ARRAY_VERTEX]
		var indices: PackedInt32Array = arrays[Mesh.ARRAY_INDEX]
		for j in range(0, indices.size(), 3):
			var triangle := PackedVector2Array()
			for k in range(3):
				var p := vertices[indices[j + k]]
				triangle.append(Vector2(p.x, p.z))
			if _polygon_area(triangle) <= 0.00001:
				continue
			var rect := Rect2(triangle[0], Vector2.ZERO)
			for p in triangle:
				rect = rect.expand(p)
			triangles.append(triangle)
			bounds.append(rect)
	var valid: Array = manifest.coordinates.valid_shape_yx
	var spacing: float = manifest.coordinates.spacing_m
	var extent := Vector2((int(valid[1]) - 1) * spacing, (int(valid[0]) - 1) * spacing)
	var domain := PackedVector2Array([Vector2.ZERO, Vector2(extent.x, 0), extent, Vector2(0, extent.y)])
	var patch_count := 0
	var triangle_count := 0
	for endpoint in endpoints.values():
		var owner: int = endpoint.reach
		var end: int = endpoint.end
		var data: Dictionary = rivers[owner]
		var p: Array = data.points_xyz_m[end]
		var center := Vector2(p[0], p[2])
		var radius := float(data.full_width_m[end]) / 2.0
		var rect := Rect2(center - Vector2.ONE * radius, Vector2.ONE * radius * 2)
		var circle := PackedVector2Array()
		for i in range(48):
			circle.append(center + Vector2.from_angle(TAU * i / 48.0) * radius)
		for i in range(4):
			circle = _half_plane(circle, domain[i], domain[(i + 1) % 4])
		var pieces: Array[PackedVector2Array] = [circle]
		for i in range(triangles.size()):
			if not rect.intersects(bounds[i], true):
				continue
			var remaining: Array[PackedVector2Array] = []
			for piece in pieces:
				remaining.append_array(_subtract_triangle(piece, triangles[i]))
			pieces = remaining
			if pieces.is_empty():
				break
		# Extend the native endpoint's UV frame, preserving its Waterways material.
		var original: Mesh = loaded_rivers[owner].mesh_instance.mesh
		var arrays := original.surface_get_arrays(0)
		var vertices: PackedVector3Array = arrays[Mesh.ARRAY_VERTEX]
		var indices: PackedInt32Array = arrays[Mesh.ARRAY_INDEX]
		var uv: PackedVector2Array = arrays[Mesh.ARRAY_TEX_UV]
		var uv2: PackedVector2Array = arrays[Mesh.ARRAY_TEX_UV2]
		var offset := 0 if end == 0 else indices.size() - 3
		var ids := [indices[offset], indices[offset + 1], indices[offset + 2]]
		var a := Vector2(vertices[ids[0]].x, vertices[ids[0]].z)
		var b := Vector2(vertices[ids[1]].x, vertices[ids[1]].z)
		var c := Vector2(vertices[ids[2]].x, vertices[ids[2]].z)
		var determinant := (b - a).cross(c - a)
		if absf(determinant) < 0.00001:
			_fail("Cannot extend degenerate Waterways endpoint for reach %s" % data.id)
			return false
		var surface := SurfaceTool.new()
		surface.begin(Mesh.PRIMITIVE_TRIANGLES)
		var count := 0
		for piece in pieces:
			if _polygon_area(piece) <= 0.00001:
				continue
			for i in range(1, piece.size() - 1):
				var face := PackedVector2Array([piece[0], piece[i + 1], piece[i]])
				var winding := (face[1] - face[0]).cross(face[2] - face[0])
				if absf(winding) <= 0.00002:
					continue
				if winding * determinant < 0:
					face.reverse()
				for point in face:
					var v := (point - a).cross(c - a) / determinant
					var w := (b - a).cross(point - a) / determinant
					surface.set_uv(uv[ids[0]] * (1 - v - w) + uv[ids[1]] * v + uv[ids[2]] * w)
					surface.set_uv2(uv2[ids[0]] * (1 - v - w) + uv2[ids[1]] * v + uv2[ids[2]] * w)
					surface.set_normal(Vector3.UP)
					surface.add_vertex(Vector3(point.x, p[1], point.y))
				triangles.append(face)
				var face_bounds := Rect2(face[0], Vector2.ZERO)
				for point in face:
					face_bounds = face_bounds.expand(point)
				bounds.append(face_bounds)
				count += 1
		if count == 0:
			continue
		surface.generate_tangents()
		var patch := MeshInstance3D.new()
		patch.name = "Endpoint_%s" % data.id
		patch.mesh = surface.commit()
		patch.material_override = original.surface_get_material(0)
		add_child(patch)
		patch_count += 1
		triangle_count += count
	print("TERRAIN_WATER_ENDPOINTS_READY patches=%s triangles=%s" % [patch_count, triangle_count])
	return true


func _make_lake() -> bool:
	var vertices := FileAccess.get_file_as_bytes(bundle_directory.path_join("lake_vertices.f32")).to_vector3_array()
	var indices := FileAccess.get_file_as_bytes(bundle_directory.path_join("lake_indices.u32")).to_int32_array()
	if vertices.size() != int(manifest.diagnostics.lake_vertex_count) or indices.size() != int(manifest.diagnostics.lake_index_count):
		_fail("Lake mesh dimensions do not match manifest")
		return false
	if indices.is_empty():
		return true
	var arrays: Array = []
	arrays.resize(Mesh.ARRAY_MAX)
	arrays[Mesh.ARRAY_VERTEX] = vertices
	var normals := PackedVector3Array()
	normals.resize(vertices.size())
	normals.fill(Vector3.UP)
	arrays[Mesh.ARRAY_NORMAL] = normals
	arrays[Mesh.ARRAY_INDEX] = indices
	var mesh := ArrayMesh.new()
	mesh.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, arrays)
	var lake := MeshInstance3D.new()
	lake.name = "LakeGuideSurface"
	lake.mesh = mesh
	var material := StandardMaterial3D.new()
	material.albedo_color = Color(0.06, 0.25, 0.36)
	material.roughness = 0.25
	material.cull_mode = BaseMaterial3D.CULL_DISABLED
	lake.material_override = material
	add_child(lake)
	return true


func _terrain_matches() -> bool:
	var width: int = manifest.coordinates.shape_yx[1]
	var valid: Array = manifest.coordinates.valid_shape_yx
	var spacing: float = manifest.coordinates.spacing_m
	for fraction in [0.25, 0.5, 0.75]:
		var x := int((int(valid[1]) - 1) * fraction)
		var y := int((int(valid[0]) - 1) * fraction)
		var actual := terrain.get_height(Vector3(x * spacing, 0, y * spacing))
		if not is_finite(actual) or absf(actual - heights[y * width + x]) > 0.001:
			return false
	for i in range(loaded_rivers.size()):
		var river = loaded_rivers[i]
		var data: Dictionary = rivers[i]
		if river.curve.point_count != data.points_xyz_m.size():
			return false
		for endpoint in [0, river.curve.point_count - 1]:
			if not is_equal_approx(river.widths[endpoint] * 2.0, data.full_width_m[endpoint]):
				return false
	return true


func _make_view() -> void:
	var environment := WorldEnvironment.new()
	environment.environment = Environment.new()
	environment.environment.background_mode = Environment.BG_COLOR
	environment.environment.background_color = Color(0.48, 0.65, 0.8)
	environment.environment.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	environment.environment.ambient_light_color = Color(0.8, 0.87, 1)
	environment.environment.ambient_light_energy = 0.6
	add_child(environment)
	var sun := DirectionalLight3D.new()
	sun.rotation_degrees = Vector3(-45, -35, 0)
	sun.light_energy = 1.4
	sun.shadow_enabled = true
	add_child(sun)
	camera = Camera3D.new()
	camera.far = 10000
	add_child(camera)
	camera.current = true
	_focus(1)
	var layer := CanvasLayer.new()
	add_child(layer)
	status = Label.new()
	status.position = Vector2(16, 16)
	status.add_theme_color_override("font_shadow_color", Color.BLACK)
	status.add_theme_constant_override("shadow_offset_x", 2)
	status.add_theme_constant_override("shadow_offset_y", 2)
	layer.add_child(status)


func _map_extent() -> Vector2:
	if manifest.is_empty():
		return Vector2(4000, 4000)
	var valid: Array = manifest.coordinates.valid_shape_yx
	var spacing: float = manifest.coordinates.spacing_m
	return Vector2((int(valid[1]) - 1) * spacing, (int(valid[0]) - 1) * spacing)


# Points of the river through the lake, or else the widest, from headwater to outlet.
func _main_river() -> PackedVector3Array:
	var by_id := {}
	for river in rivers:
		by_id[int(river.id)] = river
	var start = null
	for river in rivers:
		if int(river.start_lake_id) >= 0:
			start = river
			break
		if int(river.downstream_reach) < 0 and (start == null or river.full_width_m[-1] > start.full_width_m[-1]):
			start = river
	if start == null:
		return PackedVector3Array()
	var chain: Array = [start]
	while true:
		var widest = null
		for river in rivers:
			if int(river.downstream_reach) == int(chain[0].id) and (widest == null or river.full_width_m[-1] > widest.full_width_m[-1]):
				widest = river
		if widest == null:
			break
		chain.push_front(widest)
	while by_id.has(int(chain[-1].downstream_reach)):
		chain.append(by_id[int(chain[-1].downstream_reach)])
	var points := PackedVector3Array()
	for river in chain:
		for point in river.points_xyz_m:
			points.append(Vector3(point[0], point[1], point[2]))
	return points


func _ground(x: float, z: float) -> float:
	if heights.is_empty():
		return 0.0
	var width: int = manifest.coordinates.shape_yx[1]
	var spacing: float = manifest.coordinates.spacing_m
	var extent := _map_extent()
	var column := int(round(clampf(x, 0, extent.x) / spacing))
	var row := int(round(clampf(z, 0, extent.y) / spacing))
	return heights[row * width + column]


func _look(from: Vector3, to: Vector3, up: Vector3 = Vector3.UP) -> void:
	camera.position = from
	camera.look_at_from_position(from, to, up)


# The four fixed review views, placed from map features so they work for any map.
func _focus(preset: int) -> void:
	var extent := _map_extent()
	var center := Vector3(extent.x / 2, 0, extent.y / 2)
	center.y = _ground(center.x, center.z)
	var river := _main_river()
	if preset == 1 or river.size() < 8:
		_look(center + Vector3(0, extent.y * 0.72, 0), center, Vector3.FORWARD)
		return
	var last := river.size() - 1
	match preset:
		2:
			# High above and beyond the outlet, looking upstream.
			var outlet := river[last]
			var away := Vector3(outlet.x - center.x, 0, outlet.z - center.z).normalized()
			_look(outlet + away * 250 + Vector3(0, 450, 0), outlet.lerp(center, 0.6))
		3:
			# Just above where the main river enters the lake, looking across it.
			var inlet := river[river.size() / 2]
			var lake := Vector3.ZERO
			var count := 0
			for data in rivers:
				if int(data.end_lake_id) >= 0 and (count == 0 or data.full_width_m[-1] > count):
					var p: Array = data.points_xyz_m[-1]
					inlet = Vector3(p[0], p[1], p[2])
					count = data.full_width_m[-1]
			for data in rivers:
				if int(data.start_lake_id) >= 0:
					var p: Array = data.points_xyz_m[0]
					lake = Vector3(p[0], p[1], p[2])
			if lake == Vector3.ZERO:
				lake = center
			_look(inlet + Vector3(0, 20, 0), Vector3(lake.x, inlet.y, lake.z))
		4:
			# Ten metres above the river halfway along, looking upstream.
			var here := river[river.size() / 2]
			var ahead := river[maxi(river.size() / 2 - 20, 0)]
			_look(here + Vector3(0, 10, 0), ahead + Vector3(0, 4, 0))


func _process(delta: float) -> void:
	if camera == null:
		return
	var movement := Vector3(
		float(Input.is_physical_key_pressed(KEY_D)) - float(Input.is_physical_key_pressed(KEY_A)),
		float(Input.is_physical_key_pressed(KEY_E)) - float(Input.is_physical_key_pressed(KEY_Q)),
		float(Input.is_physical_key_pressed(KEY_S)) - float(Input.is_physical_key_pressed(KEY_W))
	)
	var multiplier := 4.0 if Input.is_physical_key_pressed(KEY_SHIFT) else 1.0
	camera.position += camera.basis * movement.normalized() * speed * multiplier * delta


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		if event.button_index == MOUSE_BUTTON_RIGHT:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED if event.pressed or mouse_look_toggled else Input.MOUSE_MODE_VISIBLE
		elif event.pressed and event.button_index == MOUSE_BUTTON_WHEEL_UP:
			speed = minf(1000, speed * 1.5)
		elif event.pressed and event.button_index == MOUSE_BUTTON_WHEEL_DOWN:
			speed = maxf(1, speed / 1.5)
	elif event is InputEventMouseMotion and Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
		camera.rotation.y -= event.relative.x * 0.003
		camera.rotation.x = clampf(camera.rotation.x - event.relative.y * 0.003, -1.5, 1.5)
	elif event is InputEventKey and event.pressed and not event.echo:
		if event.keycode == KEY_ESCAPE:
			mouse_look_toggled = false
			Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
		elif event.keycode == KEY_SPACE:
			mouse_look_toggled = not mouse_look_toggled
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED if mouse_look_toggled or Input.is_mouse_button_pressed(MOUSE_BUTTON_RIGHT) else Input.MOUSE_MODE_VISIBLE
		elif event.keycode >= KEY_1 and event.keycode <= KEY_4:
			_focus(event.keycode - KEY_0)


func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_WINDOW_FOCUS_OUT:
		mouse_look_toggled = false
		Input.mouse_mode = Input.MOUSE_MODE_VISIBLE


func _fail(message: String) -> void:
	status.text = message
	push_error(message)
	get_tree().quit(1)
