shader_type spatial;

// Plain moving water. Vertex colour red and green carry the flow direction.
uniform vec3 shallow : source_color = vec3(0.16, 0.34, 0.36);
uniform float speed = 0.7;

varying vec2 world;
varying vec2 flow;

float hash(vec2 p) {
	return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453);
}

float noise(vec2 p) {
	vec2 cell = floor(p);
	vec2 f = fract(p);
	f = f * f * (3.0 - 2.0 * f);
	return mix(mix(hash(cell), hash(cell + vec2(1.0, 0.0)), f.x),
		mix(hash(cell + vec2(0.0, 1.0)), hash(cell + vec2(1.0, 1.0)), f.x), f.y);
}

void vertex() {
	world = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xz;
	flow = COLOR.rg * 2.0 - 1.0;
}

void fragment() {
	vec2 at = world - flow * TIME * speed;
	float ripple = noise(at * 0.8) * 0.65 + noise(at * 2.1) * 0.35;
	ALBEDO = shallow + vec3((ripple - 0.5) * 0.12);
	ROUGHNESS = 0.08;
	ALPHA = 0.85;
}
