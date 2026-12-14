#define nmTex(s, uv) (texelFetch((s), clamp(ivec2(floor((uv)*vec2(textureSize((s),0)))), ivec2(0), textureSize((s),0)-ivec2(1)), 0))
/*
 * Sharpen convolution effect
 * Enhances image detail and edges
 */

void main() {
    vec2 texSize = vec2(textureSize(inputTex, 0));
    float stepPx = amount * renderScale;
    
    vec4 origColor = nmTex(inputTex, gl_FragCoord.xy / texSize);
    
    // Sharpen nm_kernel
    // -1  0 -1
    //  0  5  0
    // -1  0 -1
    float nm_kernel[9];
    nm_kernel[0] = -1.0; nm_kernel[1] = 0.0; nm_kernel[2] = -1.0;
    nm_kernel[3] = 0.0;  nm_kernel[4] = 5.0; nm_kernel[5] = 0.0;
    nm_kernel[6] = -1.0; nm_kernel[7] = 0.0; nm_kernel[8] = -1.0;
    
    vec2 offsets[9];
    offsets[0] = vec2(-stepPx, -stepPx);
    offsets[1] = vec2(0.0, -stepPx);
    offsets[2] = vec2(stepPx, -stepPx);
    offsets[3] = vec2(-stepPx, 0.0);
    offsets[4] = vec2(0.0, 0.0);
    offsets[5] = vec2(stepPx, 0.0);
    offsets[6] = vec2(-stepPx, stepPx);
    offsets[7] = vec2(0.0, stepPx);
    offsets[8] = vec2(stepPx, stepPx);
    
    vec3 conv = vec3(0.0);
    
    for (int i = 0; i < 9; i++) {
        vec3 texSample = nmTex(inputTex, (gl_FragCoord.xy + offsets[i]) / texSize).rgb;
        conv += texSample * nm_kernel[i];
    }
    
    fragColor = vec4(clamp(conv, 0.0, 1.0), origColor.a);
}
