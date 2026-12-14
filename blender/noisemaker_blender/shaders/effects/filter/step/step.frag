#define nmTex(s, uv) (texelFetch((s), clamp(ivec2(floor((uv)*vec2(textureSize((s),0)))), ivec2(0), textureSize((s),0)-ivec2(1)), 0))
/*
 * Step threshold effect
 * Creates hard edge at threshold value
 */

void main() {
    vec2 globalCoord = gl_FragCoord.xy + tileOffset;
    ivec2 texSize = textureSize(inputTex, 0);
    vec2 uv = gl_FragCoord.xy / vec2(texSize);
    vec4 color = nmTex(inputTex, uv);

    if (antialias) {
        vec3 fw = fwidth(color.rgb);
        vec3 hard = step(vec3(threshold), color.rgb);
        vec3 soft = smoothstep(threshold - fw * 0.5, threshold + fw * 0.5, color.rgb);
        color.rgb = mix(hard, soft, greaterThan(fw, vec3(0.0)));
    } else {
        color.rgb = step(threshold, color.rgb);
    }

    fragColor = color;
}
