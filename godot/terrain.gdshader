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
	vec3 grass = mix(vec3(0.26, 0.38, 0.17), vec3(0.48, 0.44, 0.29), smoothstep(5.0, 30.0, height_m));
	ALBEDO = mix(grass, vec3(0.38, 0.35, 0.29), smoothstep(0.1, 0.5, steepness));
	ROUGHNESS = 0.95;
}
