// A small near-white core is resolved at display resolution. The wider scattered
// light of every emitter adds into a shared, lower-resolution exposure.
const profiles = new WeakMap();

function opticalProfile(node) {
  if (!profiles.has(node)) {
    let seed = 2166136261;
    for (const c of node.id) seed = Math.imul(seed ^ c.charCodeAt(0), 16777619);
    // Adjacent AC numbers should have individually resolved, stable exposures.
    seed = Math.imul(seed ^ (seed >>> 16), 0x85ebca6b);
    seed = Math.imul(seed ^ (seed >>> 13), 0xc2b2ae35);
    const grain = ((seed ^ (seed >>> 16)) >>> 0) / 4294967296;
    const mass = node.kind === "root" ? 3.55 : node.kind === "feature"
      ? 1.73 + Math.min(1.18, Math.sqrt(node.children.length) * .42) + grain * .36
      : (node.parents.length > 1 ? 1.42 : 1.01) + grain * .83;
    profiles.set(node, {mass, grain, angle: (grain - .5) * .42,
      depth: (node.kind === "root" ? .9 : node.kind === "feature" ? .58 : .12) + grain * .22});
  }
  return profiles.get(node);
}

export function depthOf(node) { return opticalProfile(node).depth; }

const scatter = [[0, "9d"], [.19, "83"], [.40, "4b"], [.67, "18"], [.84, "08"], [1, "00"]];
const wing = [[0, "a8"], [.12, "87"], [.26, "4c"], [.43, "26"], [.65, "0c"], [.84, "03"], [1, "00"]];
const glint = [[0, "a3"], [.14, "65"], [.39, "27"], [.70, "09"], [1, "00"]];
const haze = [[0, "80"], [.22, "62"], [.45, "38"], [.68, "15"], [.87, "05"], [1, "00"]];

function kernel(ctx, x, y, rx, ry, angle, color, profile, alpha) {
  if (alpha <= 0 || rx < .1 || ry < .1) return;
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(angle);
  ctx.scale(rx, ry);
  ctx.globalAlpha = Math.min(1, alpha);
  const field = ctx.createRadialGradient(0, 0, 0, 0, 0, 1);
  for (const [r, a] of profile) field.addColorStop(r, color + a);
  ctx.fillStyle = field;
  ctx.fillRect(-1, -1, 2, 2);
  ctx.restore();
}

function core(ctx, star) {
  const {x, y, radius, gain, tint, white, dim} = star;
  ctx.save();
  // Resolve the center over its accumulated aura so it keeps a luminosity
  // gradient even where several exposures would otherwise saturate together.
  ctx.globalCompositeOperation = "source-over";
  ctx.globalAlpha = Math.min(1, gain);
  const r = radius * 2.35;
  const g = ctx.createRadialGradient(x, y, 0, x, y, r);
  g.addColorStop(0, dim ? "#e0e7ef" : "#ffffff");
  g.addColorStop(.18, dim ? "#c7d2de" : "#fffefa");
  g.addColorStop(.38, white + "e8");
  g.addColorStop(.61, tint + "76");
  g.addColorStop(.82, tint + "20");
  g.addColorStop(1, tint + "00");
  ctx.fillStyle = g;
  ctx.fillRect(x - r, y - r, 2 * r, 2 * r);
  ctx.restore();
}

export function emitter(node, point, palette, state, {time, motion, highlighted, hoverBoost = 0, focused, visible, axis}) {
  const profile = opticalProfile(node);
  const dim = state?.light === "dim";
  const breath = motion ? 1 + .065 * Math.sin(time * .00145 + profile.grain * 11.3) : 1;
  const activePulse = state?.active && motion ? 1 + .11 * Math.sin(time * .0028 + profile.grain * 7) : 1;
  const boost = Math.max(hoverBoost, highlighted ? 1 : 0);
  const exception = !palette && node.kind === "ac" && node.branch === "exception";
  const radius = profile.mass * (focused && node.kind !== "root" ? 1.28 : 1) * (dim ? .84 : 1.06) * (1 + .22 * boost);
  const tint = palette?.glow || (exception ? "#f6b84c" : node.color);
  const white = palette?.core || (exception ? "#fff4dc" : "#f0f5ff");
  return {x: point.x, y: point.y, radius, tint, white, angle: profile.angle, grain: profile.grain, dim, axis, boost,
    gain: (visible ? 1 : .16) * (dim ? .62 : 1.05) * (1 + .32 * boost) * breath * activePulse,
    bright: !dim && (node.kind === "root" || node.kind === "feature" || boost > 0.25)};
}

export function createStarlight() {
  const field = document.createElement("canvas");
  const light = field.getContext("2d");
  if (!light) return null;
  return function drawStars(ctx, stars, width, height) {
    const ratio = Math.min(.48, 3400 / Math.max(width, height), Math.sqrt(1000000 / (width * height)));
    const w = Math.max(1, Math.ceil(width * ratio)), h = Math.max(1, Math.ceil(height * ratio));
    if (field.width !== w || field.height !== h) { field.width = w; field.height = h; }
    light.setTransform(w / width, 0, 0, h / height, 0, 0);
    light.clearRect(0, 0, width, height);
    light.globalCompositeOperation = "lighter";
    for (const {x, y, radius, tint, gain, angle, grain, dim, axis, boost} of stars) {
      const reach = radius * (dim ? 14 : 30 + boost * 8);
      kernel(light, x, y, reach, reach * (.72 + .22 * grain), angle, tint, wing, gain * (dim ? .14 : .30));
      if (axis != null && !dim) {
        // A broad, low-energy lobe follows the outgoing branches. Neighbouring
        // groups share this light field without introducing additional points.
        const drift = radius * (5 + 3 * grain);
        kernel(light, x + Math.cos(axis) * drift, y + Math.sin(axis) * drift,
          reach * 1.16, reach * (.42 + .12 * grain), axis, tint, haze, gain * .21);
      }
      kernel(light, x, y, radius * 10.4, radius * 8.8, angle, tint, scatter, gain * .62);
    }
    ctx.save();
    ctx.globalCompositeOperation = "lighter";
    ctx.globalAlpha = 1;
    ctx.drawImage(field, 0, 0, width, height);
    for (const star of stars) {
      const {x, y, radius, tint, white, gain, angle, bright, dim, boost} = star;
      if (bright) {
        const spike = 1 + boost * 0.42;
        kernel(ctx, x, y, radius * 12.8 * spike, radius * .28, angle, white, glint, gain * (.42 + boost * .24));
        kernel(ctx, x, y, radius * 5.6 * spike, radius * .22, angle + Math.PI / 2, white, glint, gain * (.26 + boost * .18));
      }
      kernel(ctx, x, y, radius * 6.2, radius * 5.5, angle, white, wing, gain * (dim ? .36 : .86));
      core(ctx, star);
    }
    ctx.restore();
  };
}
