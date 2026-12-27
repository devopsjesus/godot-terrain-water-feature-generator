@tool
extends EditorPlugin

# The nodes are C# global classes, so they appear in "Create New Node" once the project is built.
func _enable_plugin() -> void:
	if not ClassDB.class_exists("CSharpScript"):
		push_warning("Terrain Water needs the .NET edition of Godot.")
	else:
		print("Terrain Water: build the project, then add a TerrainWaterMap node.")
