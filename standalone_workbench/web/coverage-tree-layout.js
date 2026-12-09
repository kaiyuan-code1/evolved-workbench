const palette = ["#9aa8ff", "#5ce6df", "#f7ba82", "#8fd9a8", "#d49eff", "#7cc7ff", "#f2a6c4"];
const range = (x, low, high) => Math.min(high, Math.max(low, x));

export function starCatalog(data) {
  const root = {id: data.scope.spec, kind: "root", title: data.requirements.title, children: [], parents: [], color: "#d3caef"};
  const features = new Map(data.features.map((item) => [item.id, {...item, kind: "feature", children: [], parents: []}]));
  for (const feature of features.values()) {
    const parent = features.get(feature.parent) || root;
    feature.parents = [parent];
    parent.children.push(feature);
  }
  function prepare(node, route, level) {
    node.level = level;
    node.color = palette[route % palette.length];
    node.route = route;
    for (const child of node.children) prepare(child, route, level + 1);
  }
  root.children.forEach((f, i) => prepare(f, i, 1));
  const acs = new Map();
  for (const item of data.acs) {
    const parents = [...new Set(item.features)].map((id) => features.get(id)).filter(Boolean);
    if (!parents.length) continue;
    const node = {...item, kind: "ac", children: [], parents, color: parents[0].color};
    for (const parent of parents) parent.children.push(node);
    acs.set(node.id, node);
  }
  const all = [root, ...features.values(), ...acs.values()];
  const edges = all.flatMap((to) => to.parents.map((from) => ({from, to, color: from === root ? to.color : from.color})));
  return {root, features, acs, all, edges};
}

export function projectStars(model, selected) {
  const origin = selected?.ac ? model.acs.get(selected.ac) : selected?.feature ? model.features.get(selected.feature) : model.root;
  if (!selected || !origin) return {mode: "overview", origin: model.root, nodes: model.all, edges: model.edges};
  return {mode: origin.kind, origin, nodes: [origin, ...origin.children], edges: model.edges.filter((e) => e.from === origin)};
}

// A terminal branch owns a column. A shared leaf is positioned once, between its incoming branches.
export function makeBranches(model) {
  let depth = 0;
  function visit(node) {
    depth = Math.max(depth, node.level);
    const children = node.children.filter((c) => c.kind === "feature").map(visit);
    const leaves = node.children.filter((c) => c.kind === "ac" && c.parents.length === 1);
    const ownSlot = leaves.length || !children.length ? [{owner: node, leaves, weight: 1 + Math.min(.65, leaves.length * .085)}] : [];
    const slots = [...ownSlot, ...children.flatMap((c) => c.slots)];
    return {node, children, slots};
  }
  const arms = model.root.children.map(visit);
  return {arms, slots: arms.flatMap((b) => b.slots), depth};
}

function flatField(view, branches, desktop) {
  return desktop && view.mode === "overview" && branches.depth === 1 && branches.arms.length > 0;
}

export function minimumWidth(view, branches, desktop = false) {
  if (flatField(view, branches, desktop)) return 560;
  if (view.mode === "overview") return Math.max(350, branches.slots.length * 149 + 44);
  return 340;
}

// Each real feature has a small fan of its own leaves. Offset successive rows of
// features so lower groups are seen through the gaps between the higher ones.
function placeConstellations(model, width, room, top, pos, put) {
  const hubs = model.root.children;
  const margin = Math.min(50, width * .042);
  const span = width - margin * 2;
  const bands = Math.ceil(hubs.length / Math.max(1, Math.floor(span / 215)));
  const columns = Math.ceil(hubs.length / bands);
  const slot = span / columns;
  const capacity = range(Math.floor((slot - 6) / 76), 1, 4);
  const fanDepth = (n) => Math.max(0, Math.ceil(n / capacity) - 1) * 62;
  const rows = [];
  for (let i = 0; i < hubs.length; i += columns) {
    const nodes = hubs.slice(i, i + columns);
    const extra = Math.max(...nodes.map((hub) => fanDepth(hub.children.filter((n) => n.parents.length === 1).length)));
    rows.push({nodes, height: 167 + extra});
  }
  const lead = range(room * .17, 92, 145);
  const used = rows.reduce((sum, row) => sum + row.height, 0);
  const spare = Math.max(0, room - top.y - lead - used - 32);
  let nextY = top.y + lead + spare / (rows.length + 2), floor = top.y;
  top.constellation = true;
  for (const [band, row] of rows.entries()) {
    const step = span / row.nodes.length;
    for (const [col, hub] of row.nodes.entries()) {
      const wave = Math.sin(hub.route * 2.06 + .4);
      const center = margin + (col + .5) * step + wave * Math.min(17, step * .05);
      const hubY = nextY + 17 * wave + 5 * Math.cos(col + band);
      put(hub, center, hubY, Math.min(step - 22, 212), "above");
      const leaves = hub.children.filter((n) => n.parents.length === 1);
      for (let i = 0; i < leaves.length; i += capacity) {
        const batch = leaves.slice(i, i + capacity);
        const fanWidth = batch.length <= 2 ? Math.min(step * .72, 248) : Math.min(step * .84, 298);
        const depth = Math.floor(i / capacity);
        for (const [j, leaf] of batch.entries()) {
          const u = (j + .5) / batch.length * 2 - 1;
          const bend = Math.sin((hub.route + 1) * 1.77 + (i + j) * 2.07);
          const x = center + u * fanWidth * .58 + bend * Math.min(11, step * .027);
          const y = hubY + 52 + (1 - Math.abs(u)) * 28 + bend * 15 + depth * 62;
          const point = put(leaf, x, y, Math.min(145, step / batch.length - 6), "below");
          floor = Math.max(floor, point.y + point.h + 21);
        }
      }
      floor = Math.max(floor, hubY + 45);
    }
    nextY += row.height + spare / (rows.length + 2);
  }
  const shared = [...model.acs.values()].filter((leaf) => leaf.parents.length > 1);
  const reservations = [];
  for (const leaf of shared) {
    const x = range(leaf.parents.reduce((sum, p) => sum + pos.get(p).x, 0) / leaf.parents.length, 80, width - 80);
    let y = floor + 32;
    for (const prior of reservations) if (Math.abs(x - prior.x) < 142) y = Math.max(y, prior.y + 52);
    reservations.push(put(leaf, x, y, 125, "below"));
  }
  return {pos, height: Math.max(room, floor + 27, ...reservations.map((p) => p.y + p.h + 28))};
}

// measure also applies the requested label width and alignment before reading wrapped text.
export function placeStars(model, view, branches, width, room, measure, desktop = false) {
  const pos = new Map();
  const put = (node, x, y, labelWidth, align) => {
    const h = measure(node, labelWidth, align);
    const point = {x, y, h, align};
    pos.set(node, point);
    return point;
  };
  const mid = width / 2;
  if (view.mode === "ac") {
    const top = put(view.origin, mid, 0, Math.min(620, width - 56), "above");
    top.y = Math.max(78, top.h + 29);
    return {pos, height: top.y + 39};
  }
  const focus = view.mode !== "overview";
  const top = put(view.origin, mid, 0, Math.min(focus ? 550 : 440, width - 52), "above");
  top.y = Math.max(focus ? 107 : 92, top.h + (focus ? 29 : 25));
  const y0 = top.y;
  if (flatField(view, branches, desktop)) return placeConstellations(model, width, room, top, pos, put);
  if (focus) {
    const children = view.origin.children;
    const columns = Math.min(children.length || 1, Math.max(1, Math.floor((width - 46) / 164)));
    const spread = Math.min(width - 48, Math.max(290, columns * 232));
    let bottom = y0 + 50;
    for (let offset = 0; offset < children.length; offset += columns) {
      const row = children.slice(offset, offset + columns);
      const band = spread / Math.max(columns, row.length);
      const reach = Math.min(238, Math.max(122, room * .31));
      const rowTop = offset ? bottom + 72 : y0 + reach;
      const centered = mid - row.length * band / 2;
      row.forEach((child, i) => {
        const angle = (i + .5 - row.length / 2) / Math.max(1, row.length / 2);
        const x = centered + (i + .5) * band;
        const y = rowTop + 47 * (1 - Math.abs(angle));
        const dot = put(child, x, y, Math.min(220, band - 14), "below");
        bottom = Math.max(bottom, y + dot.h + 30);
      });
    }
    return {pos, height: Math.max(bottom + 28, Math.min(room, 468))};
  }

  const pad = Math.min(37, width * .03), available = width - 2 * pad;
  const weight = branches.slots.reduce((sum, s) => sum + s.weight, 0);
  const base = Math.min(145, available / Math.max(1, branches.slots.length));
  let left = pad;
  for (const slot of branches.slots) {
    slot.x = left;
    slot.width = base + (available - base * branches.slots.length) * slot.weight / weight;
    left += slot.width;
  }
  let bottom = y0 + 60;
  const step = range((room - y0) * .285, 131, 194);
  function placeFeature(branch) {
    const {node, slots} = branch;
    const start = slots[0].x, end = slots.at(-1).x + slots.at(-1).width;
    const x = (start + end) / 2;
    const distance = Math.abs((x - mid) / mid);
    const bend = .24 * Math.sin((node.route + 1) * 2.3) + .76 * (1 - distance);
    const y = y0 + step + 43 * bend + (node.level - 1) * 141;
    const dot = put(node, x, y, Math.min(217, end - start - 12), "above");
    if (pos.get(node.parents[0])) dot.y = Math.max(y, pos.get(node.parents[0]).y + dot.h + 50);
    bottom = Math.max(bottom, dot.y + 30);
    branch.children.forEach(placeFeature);
  }
  branches.arms.forEach(placeFeature);

  for (const slot of branches.slots) {
    const owner = pos.get(slot.owner);
    let lastBottom = owner.y + 45;
    let lastY = owner.y;
    for (const [i, leaf] of slot.leaves.entries()) {
      const swing = Math.sin(i * 1.77 + slot.owner.route * 1.11);
      const x = slot.x + slot.width * (.14 + .065 * swing);
      const labelWidth = Math.min(231, slot.x + slot.width - x - 18);
      const dot = put(leaf, x, 0, labelWidth, "side");
      dot.y = Math.max(lastBottom + dot.h / 2 + 12, lastY + (i ? 46 : 70));
      // The branch rail stays to the left of the leaf captions.
      dot.rail = slot.x + Math.max(2, slot.width * .029);
      lastY = dot.y;
      lastBottom = dot.y + dot.h / 2;
      bottom = Math.max(bottom, lastBottom + 26);
    }
  }
  const shared = [...model.acs.values()].filter((ac) => ac.parents.length > 1);
  const occupied = [];
  for (const leaf of shared) {
    const owners = leaf.parents.map((p) => pos.get(p));
    const x = range(owners.reduce((sum, p) => sum + p.x, 0) / owners.length, 115, width - 115);
    const labelWidth = Math.min(244, width - 40);
    const dot = put(leaf, x, 0, labelWidth, "below");
    const near = branches.slots.filter((s) => x + labelWidth / 2 > s.x && x - labelWidth / 2 < s.x + s.width);
    let y = Math.max(...owners.map((p) => p.y)) + 95;
    for (const slot of near) for (const ac of slot.leaves) {
      const other = pos.get(ac);
      y = Math.max(y, other.y + other.h / 2 + 38);
    }
    for (const other of occupied) if (Math.abs(x - other.x) < labelWidth + 14) y = Math.max(y, other.bottom + 36);
    dot.y = y;
    occupied.push({x, bottom: y + dot.h + 19});
    bottom = Math.max(bottom, y + dot.h + 46);
  }
  return {pos, height: Math.max(bottom + 14, room)};
}

// Shared portions of a branch are painted once. Junctions route the real edges and are never data nodes.
function colorOf(edges) {
  if (edges.length === 1) return edges[0].color;
  const channels = [1, 3, 5].map((i) => Math.round(edges.reduce((sum, e) =>
    sum + parseInt(e.color.slice(i, i + 2), 16), 0) / edges.length));
  return "#" + channels.map((v) => v.toString(16).padStart(2, "0")).join("");
}

function segment(from, to, startSlope, endSlope, edges, inheritedColor) {
  const dy = to.y - from.y;
  const cp1 = {x: from.x + startSlope * dy * .37, y: from.y + dy * .37};
  const cp2 = {x: to.x - endSlope * dy * .34, y: to.y - dy * .34};
  const path = new Path2D();
  path.moveTo(from.x, from.y);
  path.bezierCurveTo(cp1.x, cp1.y, cp2.x, cp2.y, to.x, to.y);
  return {from, to, path, curves: [{p0: from, cp1, cp2, p3: to}], edges, color: colorOf(edges), inheritedColor};
}

function fanBranches(edges, start, pos, output) {
  const children = [...edges].sort((a, b) => pos.get(a.to).x - pos.get(b.to).x);
  function toward(a, b) { return range((b.x - a.x) / Math.max(1, b.y - a.y), -5.5, 5.5); }
  function grow(point, slope, group, tint) {
    const mean = group.reduce((sum, edge) => sum + pos.get(edge.to).x, 0) / group.length;
    const lowY = Math.min(...group.map((e) => pos.get(e.to).y));
    if (group.length === 1) {
      const end = pos.get(group[0].to);
      const direction = toward(point, end);
      output.push(segment(point, end, slope * .75 + direction * .25, direction * .48, group, tint));
      return;
    }
    const next = {x: point.x + (mean - point.x) * .49, y: point.y + (lowY - point.y) * .39};
    const nextSlope = toward(point, {x: mean, y: lowY}) * 1.38;
    output.push(segment(point, next, slope, nextSlope, group, tint));
    const half = Math.floor(group.length / 2);
    const color = colorOf(group);
    grow(next, nextSlope, group.slice(0, half), color);
    grow(next, nextSlope, group.slice(half), color);
  }
  if (children.length === 1) {
    grow(start, 0, children, children[0].color);
    return;
  }
  const first = Math.min(...children.map((e) => pos.get(e.to).y));
  const split = {x: start.x + 4, y: start.y + (first - start.y) * .18};
  const tint = colorOf(children);
  output.push(segment(start, split, -.11, .1, children, "#e1ddff"));
  const half = Math.floor(children.length / 2);
  grow(split, .1, children.slice(0, half), tint);
  grow(split, .1, children.slice(half), tint);
}

function leafBranches(edges, origin, pos, output) {
  const leaves = [...edges].sort((a, b) => pos.get(a.to).y - pos.get(b.to).y);
  let previous = origin, previousSlope = -.55;
  for (const [i, edge] of leaves.entries()) {
    const leaf = pos.get(edge.to);
    const tap = {x: leaf.rail + 4 + Math.sin(i * 1.24) * 5,
      y: Math.max(previous.y, leaf.y - Math.min(42, (leaf.y - previous.y) * .45))};
    const slope = Math.cos(i * 1.24) * .10;
    output.push(segment(previous, tap, previousSlope, slope, leaves.slice(i), edge.color));
    const flare = range((leaf.x - tap.x) / Math.max(1, leaf.y - tap.y), .18, 2.5);
    output.push(segment(tap, leaf, slope + flare * .12, flare * 1.19, [edge], edge.color));
    previous = tap;
    previousSlope = slope;
  }
}

function sharedBranch(edge, origin, end) {
  const dx = end.x - origin.x, dy = end.y - origin.y;
  const side = Math.sign(dx) || 1;
  const fork = {x: origin.x + dx * .85, y: origin.y + Math.min(86, dy * .28)};
  const cp1 = {x: origin.x + side * 10, y: origin.y + 32};
  const cp2 = {x: fork.x - side * 13, y: fork.y - 21};
  const cp3 = {x: fork.x + side * 20, y: fork.y + 39};
  const cp4 = {x: end.x - side * 33, y: end.y - dy * .23};
  const path = new Path2D();
  path.moveTo(origin.x, origin.y);
  path.bezierCurveTo(cp1.x, cp1.y, cp2.x, cp2.y, fork.x, fork.y);
  path.bezierCurveTo(cp3.x, cp3.y, cp4.x, cp4.y, end.x, end.y);
  return {from: origin, to: end, path,
    curves: [{p0: origin, cp1, cp2, p3: fork}, {p0: fork, cp1: cp3, cp2: cp4, p3: end}],
    edges: [edge], color: edge.color, inheritedColor: edge.color};
}

export function branchStrokes(view, pos) {
  const byParent = new Map(), output = [];
  if (pos.get(view.origin)?.constellation) {
    return view.edges.map((edge) => {
      const from = pos.get(edge.from), to = pos.get(edge.to);
      const dx = to.x - from.x, dy = to.y - from.y;
      const trunk = edge.from.kind === "root";
      const route = trunk ? edge.to.route : edge.from.route;
      const drift = Math.sin((route + 1) * 1.93) * Math.min(trunk ? 18 : 11, Math.abs(dy) * .14);
      const cp1 = {x: from.x + dx * (trunk ? .07 : .23) + drift, y: from.y + dy * .42};
      const cp2 = {x: to.x - dx * (trunk ? .29 : .34) + drift * .6, y: from.y + dy * .65};
      const path = new Path2D();
      path.moveTo(from.x, from.y);
      path.bezierCurveTo(cp1.x, cp1.y, cp2.x, cp2.y, to.x, to.y);
      return {from, to, path, curves: [{p0: from, cp1, cp2, p3: to}], edges: [edge], color: edge.color, inheritedColor: edge.color};
    });
  }
  for (const edge of view.edges) {
    if (!byParent.has(edge.from)) byParent.set(edge.from, []);
    byParent.get(edge.from).push(edge);
  }
  for (const [parent, children] of byParent) {
    const origin = pos.get(parent);
    if (view.mode !== "overview" || parent.kind === "root") {
      fanBranches(children, origin, pos, output);
      continue;
    }
    const direct = children.filter((e) => pos.get(e.to).rail != null);
    const features = children.filter((e) => e.to.kind === "feature");
    if (direct.length) leafBranches(direct, origin, pos, output);
    if (features.length) fanBranches(features, origin, pos, output);
    for (const edge of children.filter((e) => e.to.kind === "ac" && e.to.parents.length > 1)) {
      output.push(sharedBranch(edge, origin, pos.get(edge.to)));
    }
  }
  return output;
}
