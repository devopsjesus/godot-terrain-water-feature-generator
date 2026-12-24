extends SceneTree

const PREVIEW = preload("res://TerrainWaterPreview/preview.gd")


class Ribbon extends Node3D:
	var mesh_instance: MeshInstance3D


func _init() -> void:
	var preview := PREVIEW.new()
	if OS.get_cmdline_user_args().has("--controls"):
		if DisplayServer.get_name() == "headless" or not _test_controls(preview):
			Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
			push_error("Trackpad control regression; mouse capture checks require a display")
			preview.free()
			quit(1)
			return
		Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
		preview.free()
		print("TERRAIN_WATER_CONTROLS_TEST_OK")
		quit()
		return
	var square := PackedVector2Array([Vector2(0, 0), Vector2(4, 0), Vector2(4, 4), Vector2(0, 4)])
	var cases := [
		{"triangle": [Vector2(1, 1), Vector2(3, 1), Vector2(1, 3)], "area": 14.0},
		{"triangle": [Vector2(-10, -10), Vector2(20, -10), Vector2(-10, 20)], "area": 0.0},
		{"triangle": [Vector2(5, 0), Vector2(7, 0), Vector2(5, 2)], "area": 16.0},
		{"triangle": [Vector2(0, 0), Vector2(4, 0), Vector2(0, 4)], "area": 8.0},
		{"triangle": [Vector2(4, 0), Vector2(6, 0), Vector2(4, 4)], "area": 16.0},
	]
	for test in cases:
		for reverse in [false, true]:
			var triangle := PackedVector2Array(test.triangle)
			if reverse:
				triangle.reverse()
			var pieces: Array[PackedVector2Array] = preview._subtract_triangle(square, triangle)
			var area := 0.0
			for piece in pieces:
				area += preview._polygon_area(piece)
				var overlap := Geometry2D.intersect_polygons(piece, triangle)
				for polygon in overlap:
					if preview._polygon_area(polygon) > 0.0001:
						push_error("Endpoint patch overlaps a native river triangle")
						preview.free()
						quit(1)
						return
			if absf(area - float(test.area)) > 0.0001:
				push_error("Incorrect uncovered area: %s, expected %s" % [area, test.area])
				preview.free()
				quit(1)
				return
	var clipped: PackedVector2Array = preview._half_plane(square, Vector2(2, 0), Vector2(2, 4))
	if absf(preview._polygon_area(clipped) - 8.0) > 0.0001:
		push_error("Endpoint domain clipping failed")
		preview.free()
		quit(1)
		return
	if not _test_endpoint_meshes(preview):
		push_error("Endpoint mesh closure, coverage or winding regression")
		preview.free()
		quit(1)
		return
	preview.free()
	print("TERRAIN_WATER_GEOMETRY_TEST_OK clipping_cases=11 endpoint_meshes=2")
	quit()


func _test_endpoint_meshes(preview: Node3D) -> bool:
	var arrays: Array = []
	arrays.resize(Mesh.ARRAY_MAX)
	arrays[Mesh.ARRAY_VERTEX] = PackedVector3Array([
		Vector3(100, 0, 100), Vector3(104, 0, 100),
		Vector3(100, 0, 120), Vector3(104, 0, 120),
	])
	arrays[Mesh.ARRAY_NORMAL] = PackedVector3Array([Vector3.UP, Vector3.UP, Vector3.UP, Vector3.UP])
	arrays[Mesh.ARRAY_TEX_UV] = PackedVector2Array([Vector2(0, 0), Vector2(1, 0), Vector2(0, 5), Vector2(1, 5)])
	arrays[Mesh.ARRAY_TEX_UV2] = arrays[Mesh.ARRAY_TEX_UV]
	arrays[Mesh.ARRAY_INDEX] = PackedInt32Array([0, 1, 2, 1, 3, 2])
	var ribbon := Ribbon.new()
	ribbon.mesh_instance = MeshInstance3D.new()
	var mesh := ArrayMesh.new()
	mesh.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, arrays)
	var material := StandardMaterial3D.new()
	mesh.surface_set_material(0, material)
	ribbon.mesh_instance.mesh = mesh
	ribbon.add_child(ribbon.mesh_instance)
	preview.add_child(ribbon)
	preview.loaded_rivers.append(ribbon)
	preview.rivers = [{
		"id": 0, "source_start_node": 1, "source_end_node": 2,
		"start_lake_id": -1, "end_lake_id": -1,
		"points_xyz_m": [[102, 0, 100], [102, 0, 120]], "full_width_m": [4, 4],
	}]
	preview.manifest = {"coordinates": {"valid_shape_yx": [65, 65], "spacing_m": 2}}
	if not preview._close_river_ends():
		return false
	var area := 0.0
	var count := 0
	var head_covered := false
	var tail_covered := false
	var footprint := PackedVector2Array([Vector2(100, 100), Vector2(104, 100), Vector2(104, 120), Vector2(100, 120)])
	for child in preview.get_children():
		if not child is MeshInstance3D:
			continue
		count += 1
		if child.material_override != material:
			return false
		var vertices: PackedVector3Array = child.mesh.surface_get_arrays(0)[Mesh.ARRAY_VERTEX]
		for i in range(0, vertices.size(), 3):
			var triangle := PackedVector2Array()
			for j in range(3):
				var point := vertices[i + j]
				if point.y != 0:
					return false
				triangle.append(Vector2(point.x, point.z))
			if (triangle[1] - triangle[0]).cross(triangle[2] - triangle[0]) <= 0:
				return false
			area += preview._polygon_area(triangle)
			for overlap in Geometry2D.intersect_polygons(triangle, footprint):
				if preview._polygon_area(overlap) > 0.0001:
					return false
			head_covered = head_covered or Geometry2D.is_point_in_polygon(Vector2(102, 99), triangle)
			tail_covered = tail_covered or Geometry2D.is_point_in_polygon(Vector2(102, 121), triangle)
	var expected_area := 0.5 * 48 * 4 * sin(TAU / 48)
	return count == 2 and head_covered and tail_covered and absf(area - expected_area) < 0.001


func _key(code: int, pressed: bool = true) -> InputEventKey:
	var event := InputEventKey.new()
	event.keycode = code
	event.physical_keycode = code
	event.pressed = pressed
	return event


func _test_controls(preview: Node3D) -> bool:
	preview.camera = Camera3D.new()
	preview.add_child(preview.camera)
	Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
	Input.parse_input_event(_key(KEY_W))
	Input.flush_buffered_events()
	preview._process(0.5)
	Input.parse_input_event(_key(KEY_W, false))
	Input.flush_buffered_events()
	if not preview.camera.position.is_equal_approx(Vector3(0, 0, -40)):
		push_error("Button-free W movement: expected (0, 0, -40), got %s" % preview.camera.position)
		return false
	Input.parse_input_event(_key(KEY_E))
	Input.flush_buffered_events()
	preview._process(0.5)
	Input.parse_input_event(_key(KEY_E, false))
	Input.flush_buffered_events()
	if not preview.camera.position.is_equal_approx(Vector3(0, 40, -40)):
		push_error("Button-free E movement: expected (0, 40, -40), got %s" % preview.camera.position)
		return false
	var motion := InputEventMouseMotion.new()
	motion.relative = Vector2(100, 100)
	preview._unhandled_input(motion)
	if not preview.camera.rotation.is_zero_approx():
		push_error("Mouse-look changed rotation while uncaptured")
		return false
	preview._unhandled_input(_key(KEY_SPACE))
	if not preview.mouse_look_toggled or Input.mouse_mode != Input.MOUSE_MODE_CAPTURED:
		push_error("Space failed to capture mouse: toggled=%s mode=%s" % [preview.mouse_look_toggled, Input.mouse_mode])
		return false
	preview._unhandled_input(motion)
	if not preview.camera.rotation.is_equal_approx(Vector3(-0.3, -0.3, 0)):
		push_error("Captured mouse-look failed: %s" % preview.camera.rotation)
		return false
	var repeated := _key(KEY_SPACE)
	repeated.echo = true
	preview._unhandled_input(repeated)
	if not preview.mouse_look_toggled:
		push_error("Repeated Space key toggled mouse-look")
		return false
	var click := InputEventMouseButton.new()
	click.button_index = MOUSE_BUTTON_RIGHT
	click.pressed = true
	preview._unhandled_input(click)
	click.pressed = false
	preview._unhandled_input(click)
	if Input.mouse_mode != Input.MOUSE_MODE_CAPTURED:
		push_error("RMB release cleared Space-latched mouse-look")
		return false
	preview._unhandled_input(_key(KEY_SPACE))
	if preview.mouse_look_toggled or Input.mouse_mode != Input.MOUSE_MODE_VISIBLE:
		push_error("Second Space press failed to release mouse")
		return false
	click.pressed = true
	preview._unhandled_input(click)
	if Input.mouse_mode != Input.MOUSE_MODE_CAPTURED:
		push_error("Holding RMB failed to capture mouse")
		return false
	click.pressed = false
	preview._unhandled_input(click)
	if Input.mouse_mode != Input.MOUSE_MODE_VISIBLE:
		push_error("Releasing RMB failed to release mouse")
		return false
	preview._unhandled_input(_key(KEY_SPACE))
	preview._unhandled_input(_key(KEY_ESCAPE))
	if preview.mouse_look_toggled or Input.mouse_mode != Input.MOUSE_MODE_VISIBLE:
		push_error("Esc failed to clear mouse-look")
		return false
	preview._unhandled_input(_key(KEY_SPACE))
	preview._notification(Node.NOTIFICATION_WM_WINDOW_FOCUS_OUT)
	return not preview.mouse_look_toggled and Input.mouse_mode == Input.MOUSE_MODE_VISIBLE
