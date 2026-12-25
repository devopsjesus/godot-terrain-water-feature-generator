shader_type spatial;

uniform sampler2D mterrain_heightmap : filter_nearest;
uniform sampler2D mterrain_normals : filter_nearest;
uniform vec3 region_world_position;
uniform float region_size;
uniform float region_a;
uniform float region_b;
varying float height_m;
varying float steepness;

void vertex() {
	vec2 uv = (NODE_POSITION_WORLD.xz + VERTEX.xz - region_world_position.xz) / region_size;
	uv = uv * region_a + region_b;
	VERTEX.y = texture(mterrain_heightmap, uv).r;
	vec3 normal = texture(mterrain_normals, uv).rgb;
	normal.rb = normal.rb * 2.0 - 1.0;
	NORMAL = normal;
	height_m = VERTEX.y;
	steepness = 1.0 - normal.y;
}

void fragment() {
	// Damp green floors, drier high ground, bare soil on steep sides.
	vec3 floor_green = mix(vec3(0.20, 0.34, 0.14), vec3(0.30, 0.40, 0.17), smoothstep(0.003, 0.02, steepness));
	vec3 grass = mix(floor_green, vec3(0.46, 0.43, 0.26), smoothstep(60.0, 220.0, height_m));
	ALBEDO = mix(grass, vec3(0.40, 0.35, 0.28), smoothstep(0.03, 0.2, steepness));
	ROUGHNESS = 0.95;
}
