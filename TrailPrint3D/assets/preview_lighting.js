// Served as __PREVIEW_LIGHTING_JS__ (picker_server.py) into
// postProcessGenerator.html's module, right after its camera is made. Ambient occlusion for the 3D view: corners, courtyards and
// the ground next to walls get darker. The scene is drawn once, into a texture
// with depth; the occlusion comes from that depth alone, so the cost depends on
// the size of the view and not on the size of the map.
const previewAo = (function () {
    // Darkest an enclosed corner gets, and how far (share of the model's
    // radius) geometry reaches: about 2.5 mm on a 100 mm map.
    const STRENGTH = 0.85, REACH = 0.035;
    // Slow frames in a row before the effect pauses while the view moves.
    const SLOW_MS = 40, SLOW_FRAMES = 20, STILL_MS = 200;

    const VERTEX = 'varying vec2 vUv; void main() { vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }';
    const DEPTH_GLSL = `
        #include <packing>
        uniform highp sampler2D tDepth; uniform float uNear, uFar; uniform bool uOrtho;
        float depthAt(vec2 uv) { return texture2D(tDepth, uv).x; }
        float viewZ(float d) { return uOrtho ? orthographicDepthToViewZ(d, uNear, uFar) : perspectiveDepthToViewZ(d, uNear, uFar); }
        // How much smaller things get with their distance; not at all while a placing tool is open.
        float shrink(float z) { return uOrtho ? 1.0 : -z; }`;
    const uniforms = {
        tDepth: { value: null }, tColor: { value: null }, tAo: { value: null },
        uNear: { value: 1 }, uFar: { value: 1000 }, uOrtho: { value: false }, uRadius: { value: 1 }, uStrength: { value: STRENGTH },
        uProj: { value: new THREE.Vector2() }, uTexel: { value: new THREE.Vector2() },
    };
    const material = function (fragmentShader) {
        return new THREE.ShaderMaterial({ uniforms: uniforms, vertexShader: VERTEX, fragmentShader: fragmentShader,
                                          depthTest: false, depthWrite: false, toneMapped: false });
    };
    const occlusion = material(DEPTH_GLSL + `
        varying vec2 vUv; uniform float uRadius; uniform vec2 uProj, uTexel;
        vec3 viewPos(vec2 uv) { float z = viewZ(depthAt(uv)); return vec3((uv * 2.0 - 1.0) * shrink(z) / uProj, z); }
        // The surface direction, from whichever neighbour is on the same surface.
        vec3 slope(vec3 p, vec2 d) {
            vec3 a = viewPos(vUv + d) - p, b = p - viewPos(vUv - d);
            return abs(a.z) < abs(b.z) ? a : b;
        }
        void main() {
            if (depthAt(vUv) >= 1.0) { gl_FragColor = vec4(1.0); return; }
            vec3 p = viewPos(vUv);
            vec3 n = normalize(cross(slope(p, vec2(uTexel.x, 0.0)), slope(p, vec2(0.0, uTexel.y))));
            vec2 reach = min(uRadius * uProj * 0.5 / shrink(p.z), vec2(0.12));
            // 16 different turns in a 4 x 4 pattern; the blur averages exactly one pattern.
            vec2 cell = mod(floor(gl_FragCoord.xy), 4.0);
            float turn = mod(cell.x * 5.0 + cell.y * 7.0 + cell.x * cell.y * 2.0, 16.0) / 16.0;
            float sum = 0.0;
            for (int i = 0; i < 16; i++) {
                float t = (float(i) + 0.3 + 0.7 * turn) / 16.0;
                float angle = (float(i) * 0.381966 + turn) * 6.2831853;
                vec2 uv = vUv + vec2(cos(angle), sin(angle)) * t * reach;
                if (uv.x < 0.0 || uv.y < 0.0 || uv.x > 1.0 || uv.y > 1.0) continue;
                vec3 v = viewPos(uv) - p;
                float dist2 = dot(v, v);
                float fade = max(0.0, 1.0 - dist2 / (uRadius * uRadius));
                sum += fade * max(0.0, dot(v, n) / sqrt(dist2 + 1e-6) - 0.12);
            }
            gl_FragColor = vec4(vec3(clamp(1.0 - sum / 16.0 * 2.6, 0.0, 1.0)), 1.0);
        }`);
    const combine = material(DEPTH_GLSL + `
        varying vec2 vUv; uniform sampler2D tColor, tAo; uniform float uStrength, uRadius; uniform vec2 uTexel;
        void main() {
            vec4 color = texture2D(tColor, vUv);
            float d = depthAt(vUv);
            if (d < 1.0) {
                float z = viewZ(d), sum = 0.0, weight = 0.0;
                for (int x = -2; x < 2; x++) for (int y = -2; y < 2; y++) {
                    vec2 uv = vUv + (vec2(float(x), float(y)) + 0.5) * uTexel;
                    float w = max(0.001, 1.0 - abs(viewZ(depthAt(uv)) - z) / (uRadius * 0.5));
                    sum += texture2D(tAo, uv).r * w; weight += w;
                }
                // Shade toward a cool dark tone, not plain black.
                color.rgb *= mix(vec3(1.0) - uStrength * vec3(1.0, 0.97, 0.9), vec3(1.0), sum / weight);
            }
            gl_FragColor = vec4(color.rgb, 1.0);
        }`);

    const quadScene = new THREE.Scene();
    const quad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), occlusion);
    quad.frustumCulled = false;
    quadScene.add(quad);
    const quadCamera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
    const size = new THREE.Vector2();
    const background = new THREE.Color();
    let view = null, ao = null;
    let slowFrames = 0, slow = false, lastFrame = 0, lastMove = 0;
    const lastCamera = new THREE.Matrix4();

    function targets() {
        renderer.getDrawingBufferSize(size);
        if (view && view.width === size.x && view.height === size.y) return;
        if (view) { view.depthTexture.dispose(); view.dispose(); ao.dispose(); }
        view = new THREE.WebGLRenderTarget(size.x, size.y, {
            samples: 4, colorSpace: THREE.SRGBColorSpace, depthTexture: new THREE.DepthTexture(size.x, size.y, THREE.UnsignedIntType),
        });
        // three r160 tone-maps and converts to sRGB only for the canvas and for
        // targets marked like this: the picture is then the same as without the effect.
        view.isXRRenderTarget = true;
        view.texture.internalFormat = 'RGBA8';   // holds sRGB values as they are: no decoding when read
        ao = new THREE.WebGLRenderTarget(size.x, size.y, { depthBuffer: false });
    }

    // While the view moves on a device that can't keep up, skip the effect.
    function paused() {
        const now = performance.now(), took = now - lastFrame;
        lastFrame = now;
        if (!lastCamera.equals(camera.matrixWorld)) { lastCamera.copy(camera.matrixWorld); lastMove = now; }
        if (!slow) {
            slowFrames = took > SLOW_MS && !document.hidden ? slowFrames + 1 : 0;
            slow = slowFrames >= SLOW_FRAMES;
        }
        return slow && now - lastMove < STILL_MS;
    }

    return {
        enabled: renderer.capabilities.isWebGL2,
        // A new or changed model: how far the shading reaches, and a new speed check.
        fit: function (radius) { uniforms.uRadius.value = radius * REACH; slow = false; slowFrames = 0; },
        // Once per frame, before draw() (which Compare calls twice).
        frame: function () { this.skip = !this.enabled || paused(); },
        skip: false,
        draw: function () {
            if (this.skip) { renderer.render(scene, camera); return; }
            targets();
            uniforms.tDepth.value = view.depthTexture;
            uniforms.tColor.value = view.texture;
            uniforms.tAo.value = ao.texture;
            uniforms.uNear.value = camera.near;
            uniforms.uFar.value = camera.far;
            uniforms.uOrtho.value = !!camera.isOrthographicCamera;
            uniforms.uProj.value.set(camera.projectionMatrix.elements[0], camera.projectionMatrix.elements[5]);
            uniforms.uTexel.value.set(1 / size.x, 1 / size.y);
            // three clears a target with the linear color, the canvas with the sRGB one.
            const plain = scene.background;
            scene.background = background.copy(plain).convertLinearToSRGB();
            renderer.setRenderTarget(view);
            renderer.render(scene, camera);
            scene.background = plain;
            const shadows = renderer.shadowMap.autoUpdate;
            renderer.shadowMap.autoUpdate = false;
            quad.material = occlusion;
            renderer.setRenderTarget(ao);
            renderer.render(quadScene, quadCamera);
            quad.material = combine;
            renderer.setRenderTarget(null);
            renderer.render(quadScene, quadCamera);
            renderer.shadowMap.autoUpdate = shadows;
        },
    };
})();
