/**
 * GPU-side replay. Every point carries its own birth / death experiment number; the
 * only per-frame input is `uSeq` (the replay position), so scrubbing through ~15k
 * hypotheses costs nothing on the CPU.
 */

export const hypothesisVertex = /* glsl */ `
  attribute float aBorn;
  attribute float aDied;     // -1 = never refuted
  attribute float aKind;     // 0 alive-at-end, 1 refuted, 2 superseded, 3 confirmed
  attribute float aLlm;
  attribute vec3 aColor;
  attribute vec3 aDir;
  attribute float aCluster;
  uniform float uSeq;
  uniform float uTime;
  uniform float uPixel;
  uniform float uShowDead;
  uniform float uEnd;
  uniform float uFocus;      // cluster index to emphasise, -1 for none
  varying vec3 vColor;
  varying float vAlpha;
  varying float vCore;
  varying float vRing;

  void main() {
    vec3 p = position;
    float size = 0.0;
    vAlpha = 0.0;
    vCore = 0.0;
    vRing = aLlm;
    vColor = aColor;
    float dim = (uFocus >= 0.0 && abs(aCluster - uFocus) > 0.5) ? 0.25 : 1.0;

    if (uSeq >= aBorn) {
      bool dead = aDied >= 0.0 && uSeq >= aDied;
      if (aKind > 1.5 && aKind < 2.5) {
        // superseded: no recorded time, shown as inert dust
        size = 1.6;
        vAlpha = 0.16 * uShowDead;
        vColor = vec3(0.55, 0.6, 0.7);
      } else if (dead) {
        float age = uSeq - aDied;
        float flash = 1.0 - smoothstep(0.0, 5.0, age);
        p += aDir * (min(age, 40.0) * 0.035 + flash * 0.25);
        vColor = mix(vec3(0.42, 0.46, 0.56), vec3(1.0, 0.22, 0.32), flash);
        size = mix(1.4, 7.0, flash);
        vAlpha = max(0.10 * uShowDead, flash);
      } else {
        float age = uSeq - aBorn;
        float pop = 1.0 - smoothstep(0.0, 4.0, age);
        size = 3.6 + pop * 5.0;
        vAlpha = 0.85;
        vColor = mix(aColor, vec3(1.0), pop * 0.6);
        if (aKind > 2.5 && uEnd > 0.5) {
          size = 11.0;
          vCore = 1.0;
        }
        size *= 1.0 + 0.10 * sin(uTime * 2.2 + aDir.x * 12.0 + aDir.y * 7.0);
      }
    }
    vAlpha *= dim;
    vec4 mv = modelViewMatrix * vec4(p, 1.0);
    gl_PointSize = size * uPixel * (40.0 / max(0.1, -mv.z));
    gl_Position = projectionMatrix * mv;
  }
`;

export const pointFragment = /* glsl */ `
  varying vec3 vColor;
  varying float vAlpha;
  varying float vCore;
  varying float vRing;

  void main() {
    vec2 c = gl_PointCoord - 0.5;
    float d = length(c);
    if (d > 0.5) discard;
    float glow = smoothstep(0.5, 0.0, d);
    float a = glow * glow * vAlpha;
    vec3 col = mix(vColor, vec3(1.0), vCore * smoothstep(0.22, 0.0, d));
    // LLM-proposed hypotheses get a ring, so their origin stays visible
    float ring = vRing * smoothstep(0.06, 0.0, abs(d - 0.38));
    col = mix(col, vec3(0.85, 0.7, 1.0), ring);
    a = max(a, ring * vAlpha);
    gl_FragColor = vec4(col, a);
  }
`;

export const experimentVertex = /* glsl */ `
  attribute float aSeq;
  attribute float aSize;
  attribute float aSurprise;
  attribute float aOdd;      // 1 = at least one coordinate is not a number
  attribute vec3 aColor;
  uniform float uSeq;
  uniform float uPixel;
  uniform float uTime;
  uniform float uHover;      // seq of the hovered experiment, -1 for none
  uniform float uSelected;
  varying vec3 vColor;
  varying float vAlpha;
  varying float vSurprise;
  varying float vOdd;
  varying float vHot;

  void main() {
    float visible = step(aSeq, uSeq + 0.001);
    float age = uSeq - aSeq;
    float pop = visible * (1.0 - smoothstep(0.0, 3.0, age));
    bool hot = abs(aSeq - uHover) < 0.5 || abs(aSeq - uSelected) < 0.5;
    vHot = hot ? 1.0 : 0.0;
    vColor = mix(aColor, vec3(1.0), pop * 0.7 + vHot * 0.5);
    vAlpha = visible * (0.9 + pop * 0.1);
    vSurprise = aSurprise;
    vOdd = aOdd;
    float size = aSize * (1.0 + pop * 1.6 + vHot * 1.2);
    size *= 1.0 + aSurprise * 0.15 * sin(uTime * 4.0 + aSeq);
    vec4 mv = modelViewMatrix * vec4(position, 1.0);
    gl_PointSize = visible * size * uPixel * (30.0 / max(0.1, -mv.z));
    gl_Position = projectionMatrix * mv;
  }
`;

export const experimentFragment = /* glsl */ `
  varying vec3 vColor;
  varying float vAlpha;
  varying float vSurprise;
  varying float vOdd;
  varying float vHot;

  void main() {
    vec2 c = gl_PointCoord - 0.5;
    float d = length(c);
    if (d > 0.5) discard;
    float body = vOdd > 0.5
      ? smoothstep(0.08, 0.0, abs(d - 0.3))        // hollow ring: a non-numeric value
      : smoothstep(0.34, 0.24, d);                  // solid disc
    float halo = vSurprise * smoothstep(0.06, 0.0, abs(d - 0.44));
    float glow = smoothstep(0.5, 0.0, d) * 0.35;
    vec3 col = mix(vColor, vec3(1.0, 0.62, 0.1), halo);
    float a = max(max(body, halo), glow + vHot * 0.3) * vAlpha;
    gl_FragColor = vec4(col, a);
  }
`;
