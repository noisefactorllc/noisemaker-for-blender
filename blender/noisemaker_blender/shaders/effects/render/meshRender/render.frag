// Mesh Render Fragment Shader
// Blinn-Phong lighting with diffuse, specular, ambient, and rim

// Lighting uniforms

void main() {
    if (!gl_FrontFacing) discard;
    // Normalize inputs
    vec3 normal = normalize(vNormal);
    vec3 lightDir = dot(lightDirection, lightDirection) > 0.000001
        ? normalize(lightDirection)
        : vec3(0.0, 1.0, 0.0);

    // View direction from the program camera (pointing toward the camera)
    vec3 viewDir = normalize(vViewDir);

    // Ambient lighting
    vec3 ambient = ambientColor * meshColor;

    // Diffuse lighting (Lambertian)
    float diffuseFactor = max(dot(normal, lightDir), 0.0);
    vec3 diffuse = diffuseColor * diffuseFactor * meshColor * diffuseIntensity;

    // Specular lighting (Blinn-Phong)
    vec3 halfVec = lightDir + viewDir;
    float specularFactor = 0.0;
    if (dot(halfVec, halfVec) > 0.000001) {
        float specAngle = max(dot(normalize(halfVec), normal), 0.0);
        specularFactor = specAngle > 0.0 ? pow(specAngle, shininess) : 0.0;
    }
    vec3 specular = specularColor * specularFactor * specularIntensity;

    // Fresnel rim lighting
    float rimBase = max(1.0 - max(dot(normal, viewDir), 0.0), 0.0);
    float rim = rimBase > 0.0 ? pow(rimBase, rimPower) : 0.0;
    vec3 rimLight = vec3(rim) * rimIntensity;

    // Combine lighting
    vec3 color = ambient + diffuse + specular + rimLight;

    // Wireframe mode: draw edges only
    if (wireframe == 1) {
        // Use screen-space derivatives to detect edges
        vec3 ndx = dFdx(vNormal);
        vec3 ndy = dFdy(vNormal);
        float normalEdge = length(ndx) + length(ndy);

        if (normalEdge < 0.1) {
            discard;  // Discard interior pixels
        }
        color = meshColor;  // Wireframe is flat colored
    }

    // Gamma correction
    color = pow(max(color, vec3(0.0)), vec3(1.0 / 2.2));

    fragColor = vec4(color, 1.0);
}
