import {
	Cartesian2,
	PostProcessStage,
	PostProcessStageComposite,
	PostProcessStageSampleMode,
	type Billboard,
	type Scene
} from 'cesium';

export interface SelectiveBloomOptions {
	strength?: number;
	threshold?: number;
	softKnee?: number;
	radius?: number;
	onlyNightSide?: boolean;
}

const extractShader = `
uniform sampler2D colorTexture;
uniform sampler2D depthTexture;
uniform float threshold;
uniform float softKnee;
uniform bool onlyNightSide;
in vec2 v_textureCoordinates;

void main() {
    out_FragColor = vec4(0.0, 0.0, 0.0, 1.0);
#ifdef CZM_SELECTED_FEATURE
    // Exclude marker pixels BEFORE blurring, so they cannot generate halos.
    if (czm_selected()) {
        return;
    }
#endif

    float night = 1.0;
    if (onlyNightSide) {
        float depth = texture(depthTexture, v_textureCoordinates).r;
        // The built-in Sun has its own bloom; don't bloom the sky again.
        if (depth >= 1.0 || depth <= 0.0) {
            return;
        }
        vec4 eye = czm_windowToEyeCoordinates(gl_FragCoord.xy, depth);
        vec3 world = (czm_inverseView * vec4(eye.xyz / eye.w, 1.0)).xyz;
        float sunlight = dot(normalize(world), czm_sunDirectionWC);
        night = 1.0 - smoothstep(-0.15, 0.05, sunlight);
    }

    vec3 color = texture(colorTexture, v_textureCoordinates).rgb;
    float luminance = dot(color, vec3(0.2126, 0.7152, 0.0722));
    float contribution = smoothstep(threshold - softKnee, threshold + softKnee, luminance);
    out_FragColor = vec4(color * contribution * night, 1.0);
}
`;

const blurShader = `
uniform sampler2D colorTexture;
uniform vec2 direction;
uniform float radius;
in vec2 v_textureCoordinates;

void main() {
    vec2 step = direction * radius / czm_viewport.zw;
    // Bilinear Gaussian blur: five samples approximate a nine-tap kernel.
    vec3 color = texture(colorTexture, v_textureCoordinates).rgb * 0.2270270270;
    color += texture(colorTexture, v_textureCoordinates + step * 1.3846153846).rgb * 0.3162162162;
    color += texture(colorTexture, v_textureCoordinates - step * 1.3846153846).rgb * 0.3162162162;
    color += texture(colorTexture, v_textureCoordinates + step * 3.2307692308).rgb * 0.0702702703;
    color += texture(colorTexture, v_textureCoordinates - step * 3.2307692308).rgb * 0.0702702703;
    out_FragColor = vec4(color, 1.0);
}
`;

const compositeShader = `
uniform sampler2D colorTexture;
uniform sampler2D bloomTexture;
uniform float strength;
in vec2 v_textureCoordinates;

void main() {
    vec4 color = texture(colorTexture, v_textureCoordinates);
#ifdef CZM_SELECTED_FEATURE
    // Nearby city-light glow must not wash out the markers themselves.
    if (czm_selected()) {
        out_FragColor = color;
        return;
    }
#endif
    vec3 glow = texture(bloomTexture, v_textureCoordinates).rgb;
    out_FragColor = vec4(color.rgb + glow * strength, color.a);
}
`;

export function createSelectiveBloom(scene: Scene, options: SelectiveBloomOptions = {}) {
	const extract = new PostProcessStage({
		fragmentShader: extractShader,
		uniforms: {
			threshold: options.threshold ?? 0.55,
			softKnee: options.softKnee ?? 0.12,
			onlyNightSide: options.onlyNightSide ?? true
		}
	});
	const radius = options.radius ?? 1.25;
	const horizontal = new PostProcessStage({
		fragmentShader: blurShader,
		sampleMode: PostProcessStageSampleMode.LINEAR,
		uniforms: { direction: new Cartesian2(1, 0), radius }
	});
	const vertical = new PostProcessStage({
		fragmentShader: blurShader,
		sampleMode: PostProcessStageSampleMode.LINEAR,
		uniforms: { direction: new Cartesian2(0, 1), radius }
	});
	const glow = new PostProcessStageComposite({ stages: [extract, horizontal, vertical] });
	const composite = new PostProcessStage({
		fragmentShader: compositeShader,
		uniforms: { bloomTexture: glow.name, strength: options.strength ?? 0.14 }
	});
	const stage = new PostProcessStageComposite({
		stages: [glow, composite],
		inputPreviousStageTexture: false
	});
	scene.postProcessStages.add(stage);

	let excluded: Billboard[] = [];
	let refreshAfterRender = false;

	function updateSelection() {
		extract.selected = [...excluded];
		composite.selected = [...excluded];
	}

	const removePostRender = scene.postRender.addEventListener(() => {
		if (refreshAfterRender && excluded.every((feature) => feature.ready)) {
			updateSelection();
			refreshAfterRender = false;
			scene.requestRender();
		}
	});

	return {
		stage,
		setExcludedFeatures(features: readonly Billboard[]) {
			excluded = [...features];
			updateSelection();
			refreshAfterRender = true;
			scene.requestRender();
		},
		destroy() {
			removePostRender();
			if (!scene.isDestroyed() && !stage.isDestroyed()) {
				scene.postProcessStages.remove(stage);
			}
		}
	};
}
