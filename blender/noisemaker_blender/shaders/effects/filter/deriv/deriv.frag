#define nmTex(s, uv) (texelFetch((s), clamp(ivec2(floor((uv)*vec2(textureSize((s),0)))), ivec2(0), textureSize((s),0)-ivec2(1)), 0))
/*
 * Derivative-based edge detection
 * Computes image derivatives to highlight edges
 */

vec3 desaturate(vec3 color) {
    float avg = 0.2126 * color.r + 0.7152 * color.g + 0.0722 * color.b;
    return vec3(avg);
}

void main() {
    ivec2 texSize = textureSize(inputTex, 0);
    vec2 texelSize = 1.0 / vec2(texSize);
    vec2 localUV = gl_FragCoord.xy * texelSize;
    
    float radiusPixels = amount * renderScale;
    radiusPixels = min(radiusPixels, 256.0);
    
    vec4 color = nmTex(inputTex, localUV);
    vec3 center = desaturate(color.rgb);
    vec3 right = desaturate(nmTex(inputTex, localUV + vec2(radiusPixels, 0.0) * texelSize).rgb);
    vec3 bottom = desaturate(nmTex(inputTex, localUV + vec2(0.0, radiusPixels) * texelSize).rgb);
    
    vec3 dx = center - right;
    vec3 dy = center - bottom;
    
    vec3 dist = sqrt(dx * dx + dy * dy) * 2.5;
    
    fragColor = vec4(clamp(color.rgb * dist, 0.0, 1.0), color.a);
}
