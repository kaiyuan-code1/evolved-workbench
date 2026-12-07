import {starCatalog, makeBranches, projectStars, minimumWidth, placeStars, branchStrokes} from "./coverage-tree-layout.js";
import {createStarlight, depthOf, emitter} from "./coverage-starlight.js";

const motionPreference = matchMedia("(prefers-reduced-motion: reduce)");
const desktop = matchMedia("(min-width: 701px)");

const lights = {
  red: {glow: "#ff626c", core: "#ffe0e4"},
  silver: {glow: "#c0d7ed", core: "#f0f7ff"},
  gold: {glow: "#ffbf51", core: "#fff3d8"},
  dim: {glow: "#748199", core: "#a5b0c3"},
};
const lightNames = {red: "失败或阻塞", silver: "正在执行", gold: "已通过", dim: "暂无已确认状态"};

function descendants(model) {
  const byNode = new Map();
  function visit(node) {
    if (byNode.has(node)) return byNode.get(node);
    const ids = new Set(node.kind === "ac" ? [node.id] : node.children.flatMap((child) => [...visit(child)]));
    byNode.set(node, ids);
    return ids;
  }
  visit(model.root);
  return byNode;
}

function summarize(ids, rows) {
  let passed = 0, red = false, silver = false, active = false;
  for (const id of ids) {
    const row = rows.get(id);
    if (!row) continue;
    red ||= row.light === "red";
    silver ||= row.light === "silver";
    active ||= row.agents.length > 0;
    if (row.light === "gold") passed++;
  }
  const light = red ? "red" : ids.size && passed === ids.size ? "gold" : silver ? "silver" : "dim";
  return {light, active: active && (light === "red" || light === "silver")};
}

function skyLayer(width, height, star) {
  const sky = document.createElement("canvas");
  // Only the quiet sky texture is tiled. Data, curves and stars use the actual map coordinates.
  sky.width = 593;
  sky.height = 473;
  const ink = sky.getContext("2d");
  if (!ink) return () => {};
  let seed = 32021;
  const random = () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296);
  for (let i = 0; i < 172; i++) {
    const x = random() * sky.width, y = random() * sky.height;
    const radius = .28 + random() ** 3 * .72;
    ink.fillStyle = `rgba(193,211,247,${.10 + random() * .37})`;
    ink.beginPath();
    ink.arc(x, y, radius, 0, Math.PI * 2);
    ink.fill();
  }
  return (ctx) => {
    ctx.fillStyle = ctx.createPattern(sky, "repeat");
    ctx.fillRect(0, 0, width, height);
    const glow = ctx.createRadialGradient(star.x, star.y, 0, star.x, star.y, Math.min(width * .4, 335));
    glow.addColorStop(0, "rgba(120,108,203,.087)");
    glow.addColorStop(.53, "rgba(90,91,170,.035)");
    glow.addColorStop(1, "rgba(29,44,101,0)");
    ctx.fillStyle = glow;
    ctx.fillRect(0, 0, width, height);
  };
}

export function createCoverageMap({$, element, onFeature, onAC, onRoot, onReset}) {
  const plot = $("map-plot"), field = $("map-nodes"), scroll = plot.parentElement;
  const canvas = plot.querySelector("canvas"), reset = $("map-reset");
  const ctx = canvas.getContext("2d");
  const drawStars = ctx && createStarlight();
  plot.toggleAttribute("data-starlight", Boolean(drawStars));
  let data, model, groups, branches, view, filter, selected;
  let glyphs = new Map(), positions, cachedSky, paths = [], frame = 0;
  let previousScreen = null, transition = null, needsLayout = true, resetScroll = false;
  let lastWidth = 0, lastRoom = 0, lastHeight = 0;
  let activity = null, liveRows = new Map(), nodeIds = new Map(), nodeActivity = new Map();
  let strokeActivity = new WeakMap(), animationTimer, placed;
  let axes = new Map(), labelCutouts = null;
  let hovered = null, keyboard = null, projected, projectedFrom;
  const camera = {x: 0, y: 0, targetX: 0, targetY: 0};

  function redraw() {
    if (!frame) frame = requestAnimationFrame(paint);
  }

  function updateActivity() {
    strokeActivity = new WeakMap();
    nodeActivity = new Map([...nodeIds].map(([node, ids]) => [node, summarize(ids, liveRows)]));
    for (const [node, glyph] of glyphs) updateBadge(glyph, node);
  }

  function setActivity(snapshot) {
    activity = snapshot;
    liveRows = snapshot?.visibleRows || new Map();
    updateActivity();
    clearTimeout(animationTimer);
    animationTimer = undefined;
    redraw();
  }

  function updateBadge(g, node) {
    const result = activity && nodeActivity.get(node);
    const row = node.kind === "ac" ? liveRows.get(node.id) : null;
    const count = row?.agents.length || 0;
    const label = result && (row?.label || (activity.phase === "ready"
      ? lightNames[result.light] : activity.phase === "loading" ? "核对活动中" : "当前活动待确认"));
    if (result) {
      const {glow, core} = lights[result.light];
      g.button.dataset.activityLight = result.light;
      g.button.style.setProperty("--cluster", glow);
      g.button.style.setProperty("--activity-core", core);
    } else {
      delete g.button.dataset.activityLight;
      g.button.style.setProperty("--cluster", node.color);
      g.button.style.removeProperty("--activity-core");
    }
    g.badge.hidden = !count;
    g.badge.textContent = count || "";
    g.button.dataset.agentCount = String(count);
    g.actor.hidden = !count;
    g.meta.hidden = Boolean(count);
    const names = count ? row.agents.map((agent) => [agent.name, agent.action].filter(Boolean).join(" · ")) : [];
    g.actorName.textContent = count ? row.agents[0].name : "";
    g.actorAction.textContent = count ? row.agents[0].action + (count > 1 ? ` +${count - 1}` : "") : "";
    g.button.title = [node.title, label, row?.reason, ...names].filter(Boolean).join(" · ");
    g.button.setAttribute("aria-label", [g.baseLabel || node.title, label, ...names]
      .filter(Boolean).join("，"));
  }

  function updateText(g, node) {
    const focus = view.origin === node && view.mode !== "overview";
    let meta, description = "";
    if (node.kind === "root") {
      meta = [node.id, node.children.length + " 个功能", model.acs.size + " 条 AC"].join(" · ");
      if (focus && !node.children.length) description = "无子节点";
    } else if (node.kind === "feature") {
      const group = groups.get(node.id);
      const children = node.children.filter((n) => n.kind === "feature");
      const acs = node.children.filter((n) => n.kind === "ac");
      const hint = group && !group.total ? "无验收标准" : group?.normalOnly ? "仅列正常" : "";
      g.button.dataset.review = String(Boolean(hint));
      meta = focus ? [node.id, children.length + " 个子功能", acs.length + " 条直属 AC"].join(" · ")
        : [group ? group.total + " 条 AC" : node.id, hint].filter(Boolean).join(" · ");
      if (focus) {
        const exception = acs.filter((ac) => ac.branch === "exception").length;
        description = !node.children.length ? "无子节点" : acs.length
          ? (acs.length - exception) + " 条正常场景 · " + exception + " 条异常场景" : "";
      }
    } else {
      const share = node.parents.length > 1 ? "共享 · " + node.parents.length + " 个功能" : "";
      meta = [node.id, node.branch === "exception" ? "异常" : "正常", share].filter(Boolean).join(" · ");
      if (focus) description = "无子节点";
    }
    if (g.meta.textContent !== meta || g.description.textContent !== description) {
      g.meta.textContent = meta;
      g.description.textContent = description;
      g.description.hidden = !description;
      needsLayout = true;
    }
    g.baseLabel = [node.title, meta, description,
      node.kind === "ac" && node.parents.length > 1 ? "共同归属 " + node.parents.map((p) => p.title).join("、") : ""].filter(Boolean).join("，");
    updateBadge(g, node);
  }

  function activate(node) {
    if (node.kind === "root") onRoot();
    else if (node.kind === "feature") onFeature(node.id);
    else {
      const owner = node.parents.find((p) => p.id === selected?.feature)
        || node.parents.find((p) => filter?.filtering && filter.visibleLinks.get(p.id)?.has(node.id)) || node.parents[0];
      onAC(node.id, owner?.id);
    }
  }

  function createGlyph(node) {
    const button = element("button", null, "map-node map-" + node.kind);
    button.type = "button";
    button.dataset.kind = node.kind;
    button.dataset.nodeId = node.id;
    button.dataset.parents = JSON.stringify(node.parents.map((p) => p.id));
    button.style.setProperty("--cluster", node.color);
    button.title = node.title;
    if (node.kind === "ac") {
      button.dataset.branch = node.branch;
      button.dataset.shared = String(node.parents.length > 1);
      if (node.parents.length > 1) {
        button.style.setProperty("--owner-a", node.parents[0].color);
        button.style.setProperty("--owner-b", node.parents[1].color);
      }
    }
    const pin = element("i", null, "map-pin");
    pin.setAttribute("aria-hidden", "true");
    const label = element("span", null, "map-label");
    const meta = element("small", "", "map-meta");
    const description = element("span", "", "map-description");
    const actor = element("small", null, "map-actor"), actorName = element("span"), actorAction = element("span");
    actor.hidden = true;
    actor.append(actorName, actorAction);
    if (node.kind === "ac") {
      const code = element("small", node.id, "map-code");
      code.setAttribute("aria-hidden", "true");
      label.append(code);
    }
    const title = element("strong", node.title);
    label.append(title, meta, actor, description);
    const badge = element("span", null, "map-activity-badge");
    badge.hidden = true;
    badge.setAttribute("aria-hidden", "true");
    button.append(pin, label, badge);
    button.addEventListener("click", () => activate(node));
    button.addEventListener("pointerenter", () => { hovered = node; redraw(); });
    button.addEventListener("pointerleave", () => { if (hovered === node) hovered = null; redraw(); });
    button.addEventListener("focus", () => { keyboard = node; redraw(); });
    button.addEventListener("blur", () => { if (keyboard === node) keyboard = null; redraw(); });
    return {button, label, title, meta, description, badge, actor, actorName, actorAction};
  }

  function lit(node) {
    if (!filter?.filtering || view.mode !== "overview" || node === model.root) return true;
    return node.kind === "feature" ? filter.visibleFeatures.has(node.id)
      : node.parents.some((owner) => filter.visibleLinks.get(owner.id)?.has(node.id));
  }

  function show(newData, summaries, match, selection) {
    const scopeChanged = newData !== data;
    if (scopeChanged) {
      data = newData;
      model = starCatalog(data);
      branches = makeBranches(model);
      nodeIds = descendants(model);
      updateActivity();
    }
    filter = match;
    selected = selection;
    groups = new Map(summaries.map((g) => [g.id, g]));
    const next = projectStars(model, selected);
    if (scopeChanged || next.mode !== view?.mode || next.origin !== view?.origin) {
      previousScreen = null;
      if (view && !scopeChanged && !motionPreference.matches && plot.getBoundingClientRect().width) {
        previousScreen = new Map([...glyphs].map(([node, g]) => {
          const box = g.button.getBoundingClientRect();
          return [node, {x: box.left + box.width / 2, y: box.top + box.height / 2}];
        }));
      }
      view = next;
      transition = null;
      hovered = keyboard = null;
      camera.x = camera.y = camera.targetX = camera.targetY = 0;
      needsLayout = true;
      resetScroll = true;
      const nextGlyphs = new Map();
      for (const node of view.nodes) {
        const g = glyphs.get(node) || createGlyph(node);
        g.button.dataset.role = node === view.origin ? "origin" : node.kind === "ac" ? "leaf" : "branch";
        g.button.dataset.visibleParents = JSON.stringify(node === view.origin ? [] :
          view.mode === "overview" ? node.parents.map((p) => p.id) : [view.origin.id]);
        nextGlyphs.set(node, g);
      }
      glyphs = nextGlyphs;
      field.replaceChildren(...[...glyphs.values()].map((g) => g.button));
      plot.dataset.mode = view.mode;
      plot.dataset.originId = view.origin.id;
      plot.style.minWidth = minimumWidth(view, branches, desktop.matches) + "px";
    }
    for (const [node, g] of glyphs) {
      updateText(g, node);
      const on = lit(node);
      g.button.dataset.matchTitle = String(node.kind === "ac" && on && Boolean(filter?.filtering) && filter.acCount <= 3);
      g.button.tabIndex = on ? 0 : -1;
      g.button.dataset.light = view.mode === "overview" && !filter?.filtering ? "base" : on ? "on" : "off";
      g.button.setAttribute("aria-pressed", String(view.mode !== "overview" && node === view.origin));
      if (node.kind === "ac") g.button.dataset.highlightedOwners = JSON.stringify(node.parents.filter((p) =>
        view.mode === "feature" ? p === view.origin : view.mode === "ac" || (filter?.filtering && lit(p) && lit(node))).map((p) => p.id));
    }
    reset.disabled = view.mode === "overview" && !filter?.filtering;
    redraw();
  }

  function measure(node, width, align) {
    const g = glyphs.get(node);
    g.button.dataset.label = align;
    g.button.style.setProperty("--label-width", Math.max(54, width) + "px");
    if (node.kind === "feature" && view.mode === "overview" && desktop.matches) {
      const anchor = g.button.getBoundingClientRect();
      const text = document.createRange();
      text.selectNodeContents(g.title);
      const box = text.getBoundingClientRect();
      // Leave the rendered text clear, including the count directly beneath it.
      // Measure on layout, never while animating or moving the pointer.
      g.caption = {x: box.left - anchor.left - anchor.width / 2 - 4,
        y: box.top - anchor.top - anchor.height / 2 - 2, w: box.width + 8,
        h: g.label.getBoundingClientRect().bottom - box.top + 3};
    } else g.caption = null;
    return g.label.offsetHeight;
  }

  function litEdge(edge) {
    if (!filter?.filtering || view.mode !== "overview") return true;
    return edge.to.kind === "ac" ? filter.visibleLinks.get(edge.from.id)?.has(edge.to.id) : lit(edge.to);
  }

  function activityForEdges(edges) {
    if (!activity) return null;
    if (!strokeActivity.has(edges)) {
      const ids = new Set(edges.flatMap(({to}) => [...nodeIds.get(to)]));
      strokeActivity.set(edges, summarize(ids, liveRows));
    }
    return strokeActivity.get(edges);
  }

  function draw(time, width) {
    if (!positions) return;
    let pos = positions;
    let progress = 1;
    if (transition && !motionPreference.matches) progress = Math.min(1, (time - transition.start) / 430);
    if (transition && progress < 1) {
      const t = 1 - (1 - Math.max(0, progress)) ** 3;
      pos = new Map();
      for (const [node, target] of positions) {
        const start = transition.from.get(node);
        pos.set(node, {...target, x: start.x + (target.x - start.x) * t,
          y: start.y + (target.y - start.y) * t,
          rail: target.rail == null ? undefined : target.rail + (start.x - target.x) * (1 - t)});
      }
    } else {
      transition = null;
    }
    const canAnimate = !motionPreference.matches && !document.hidden;
    const parallax = canAnimate && desktop.matches && view.mode === "overview" && pos.size <= 160;
    const oldX = camera.x, oldY = camera.y;
    if (parallax) {
      camera.x += (camera.targetX - camera.x) * .36;
      camera.y += (camera.targetY - camera.y) * .36;
      if (Math.abs(camera.targetX - camera.x) < .08) camera.x = camera.targetX;
      if (Math.abs(camera.targetY - camera.y) < .08) camera.y = camera.targetY;
    } else camera.x = camera.y = 0;
    if (camera.x || camera.y) {
      if (projectedFrom !== pos || oldX !== camera.x || oldY !== camera.y) {
        projectedFrom = pos;
        projected = new Map([...pos].map(([node, p]) => {
          const depth = depthOf(node);
          return [node, {...p, x: p.x + camera.x * depth, y: p.y + camera.y * depth,
            rail: p.rail == null ? undefined : p.rail + camera.x * depth}];
        }));
      }
      pos = projected;
    } else projectedFrom = null;
    if (placed !== pos) {
      axes = new Map();
      labelCutouts = new Path2D();
      labelCutouts.rect(0, 0, width, lastHeight);
      for (const [node, point] of pos) {
        const g = glyphs.get(node);
        g.button.style.left = point.x + "px";
        g.button.style.top = point.y + "px";
        if (g.caption) labelCutouts.rect(point.x + g.caption.x, point.y + g.caption.y, g.caption.w, g.caption.h);
        let vx = 0, vy = 0;
        for (const child of node.children) {
          const end = pos.get(child);
          if (!end) continue;
          const dx = end.x - point.x, dy = end.y - point.y;
          const length = Math.max(1, Math.hypot(dx, dy));
          vx += dx / length; vy += dy / length;
        }
        if (Math.hypot(vx, vy) > .1) axes.set(node, Math.atan2(vy, vx));
      }
      placed = pos;
      paths = branchStrokes(view, pos);
    }
    if (!ctx) return;
    // Keep every HTML node usable even on graphs larger than a browser's canvas backing store.
    const ratio = Math.min(window.devicePixelRatio || 1, 2, 12000 / Math.max(width, lastHeight),
      Math.sqrt(12000000 / (width * lastHeight)));
    const pixelWidth = Math.max(1, Math.round(width * ratio)), pixelHeight = Math.max(1, Math.round(lastHeight * ratio));
    if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
      canvas.width = pixelWidth;
      canvas.height = pixelHeight;
    }
    ctx.setTransform(pixelWidth / width, 0, 0, pixelHeight / lastHeight, 0, 0);
    ctx.clearRect(0, 0, width, lastHeight);
    ctx.globalAlpha = 1;
    cachedSky(ctx);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    const inspected = hovered || keyboard;
    let animate = false;
    ctx.save();
    ctx.clip(labelCutouts, "evenodd");
    ctx.globalCompositeOperation = "lighter";
    for (const {edges, path, color, inheritedColor, from, to} of paths) {
      const edge = edges[0];
      const illuminated = edges.some(litEdge);
      const shared = edge.to.kind === "ac" && edge.to.parents.length > 1;
      const major = edge.from === model.root || edge.to.kind === "feature";
      const result = activityForEdges(edges);
      const palette = result && lights[result.light];
      if (illuminated && result?.active) animate = true;
      const traced = inspected && edges.some((e) => e.from === inspected || e.to === inspected);
      const alpha = (illuminated ? 1 : .17) * (result?.light === "dim" ? .69 : 1)
        * (inspected && !traced ? .60 : 1);
      const tint = palette?.glow || color;
      const beam = ctx.createLinearGradient(from.x, from.y, to.x, to.y);
      beam.addColorStop(0, (palette?.glow || inheritedColor) + "be");
      beam.addColorStop(.23, tint + (traced ? "80" : "47"));
      beam.addColorStop(.56, tint + (traced ? "79" : "31"));
      beam.addColorStop(.85, tint + "64");
      beam.addColorStop(1, (palette?.core || color) + "d9");
      ctx.strokeStyle = beam;
      const weight = (major ? 1.03 : shared ? .94 : .78) + Math.log2(edges.length) * .16;
      ctx.globalAlpha = alpha * .13;
      ctx.lineWidth = weight * 3;
      ctx.stroke(path);
      ctx.globalAlpha = alpha;
      ctx.lineWidth = weight * (traced ? 1.36 : 1);
      ctx.stroke(path);
    }
    ctx.restore();
    plot.dataset.activeEdges = String(view.edges.filter(litEdge).length);
    ctx.globalAlpha = 1;
    const stars = [];
    for (const [node, point] of pos) {
      const result = activity && nodeActivity.get(node);
      if (lit(node) && result?.active) animate = true;
      stars.push(emitter(node, point, result && lights[result.light], result, {time, motion: canAnimate, axis: axes.get(node),
        visible: lit(node), highlighted: node === inspected, focused: view.mode !== "overview" && node === view.origin}));
    }
    if (drawStars) drawStars(ctx, stars, width, lastHeight);
    if (transition || (parallax && (camera.x !== camera.targetX || camera.y !== camera.targetY))) redraw();
    else if (animate && canAnimate && !animationTimer) {
      animationTimer = setTimeout(() => {
        animationTimer = undefined;
        redraw();
      }, 85);
    }
  }

  function paint(time) {
    frame = 0;
    if (!view || !scroll.clientWidth || !plot.getClientRects().length) return;
    const room = Math.max(282, Math.min(1120, Math.floor(window.innerHeight -
      (scroll.getBoundingClientRect().top + window.scrollY) - (scroll.nextElementSibling?.offsetHeight || 30) - 13)));
    scroll.style.setProperty("--map-room", room + "px");
    const minimum = minimumWidth(view, branches, desktop.matches);
    plot.style.minWidth = minimum + "px";
    const width = Math.max(scroll.clientWidth, minimum);
    if (needsLayout || lastRoom !== room || lastWidth !== width) {
      lastWidth = width;
      lastRoom = room;
      needsLayout = false;
      const layout = placeStars(model, view, branches, width, room, measure, desktop.matches);
      positions = layout.pos;
      lastHeight = Math.ceil(layout.height);
      plot.style.height = lastHeight + "px";
      if (resetScroll) {
        scroll.scrollTop = 0;
        scroll.scrollLeft = Math.max(0, positions.get(view.origin).x - scroll.clientWidth / 2);
        resetScroll = false;
      }
      const bounds = plot.getBoundingClientRect();
      if (previousScreen?.has(view.origin) && !motionPreference.matches) {
        const from = new Map();
        for (const node of view.nodes) {
          const start = previousScreen.get(node) || previousScreen.get(view.origin);
          from.set(node, {x: start.x - bounds.left, y: start.y - bounds.top});
        }
        transition = {start: time, from};
      } else transition = null;
      previousScreen = null;
      if (ctx) cachedSky = skyLayer(width, lastHeight, positions.get(view.origin));
    }
    draw(time, width);
  }

  reset.addEventListener("click", onReset);
  plot.addEventListener("pointermove", (event) => {
    if (event.pointerType !== "mouse" || motionPreference.matches || !desktop.matches ||
        view?.mode !== "overview" || view.nodes.length > 160) return;
    const box = scroll.getBoundingClientRect();
    camera.targetX = ((event.clientX - box.left) / box.width - .5) * 10;
    camera.targetY = ((event.clientY - box.top) / box.height - .5) * 6;
    redraw();
  });
  plot.addEventListener("pointerleave", () => { camera.targetX = camera.targetY = 0; redraw(); });
  desktop.addEventListener("change", () => { needsLayout = true; redraw(); });
  const observer = new ResizeObserver(redraw);
  observer.observe(scroll);
  window.addEventListener("resize", redraw);
  motionPreference.addEventListener("change", () => { transition = null; redraw(); });
  document.addEventListener("visibilitychange", () => {
    clearTimeout(animationTimer);
    animationTimer = undefined;
    if (!document.hidden) redraw();
  });
  document.fonts?.ready.then(() => { needsLayout = true; redraw(); });
  return {show, redraw, setActivity};
}
