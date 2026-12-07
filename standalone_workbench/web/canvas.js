const PROJECT = "$project";
const MIN_ZOOM = 0.45;
const MAX_ZOOM = 1.4;
const TRACK_SPACING = 6;

function placeCards(nodes, attachments) {
  const keys = new Set(nodes.map(node => node.key));
  const children = new Map();
  for (const node of nodes) {
    const parent = keys.has(node.parent) ? node.parent : PROJECT;
    if (!children.has(parent)) children.set(parent, []);
    children.get(parent).push(node);
  }

  const columns = [];
  function column(width) {
    const lane = {index: columns.length, x: 0, width, nextY: 300, aboveUsed: false, sources: 0};
    columns.push(lane);
    return lane;
  }
  const rootLane = column(153);
  const project = {id: PROJECT, primary: true, column: rootLane, y: 110, height: 137,
    railIndex: rootLane.sources++};
  const cards = [project];
  const queue = [];

  function enqueue(parent) {
    const entries = children.get(parent.id) ?? [];
    for (let index = entries.length - 1; index >= 0; index -= 1) {
      queue.push({node: entries[index], parent});
    }
  }

  function nextRow(lane, height) {
    const y = lane.nextY;
    lane.nextY += height + 20;
    return y;
  }

  enqueue(project);
  while (queue.length) {
    const {node, parent} = queue.pop();
    const primary = parent.primary && node.branch === "main";
    const lane = primary ? column(210) : parent.column;
    const height = primary ? 137 : 76;
    const above = parent.primary && node.branch === "exception" && !lane.aboveUsed;
    if (above) lane.aboveUsed = true;
    const y = primary ? 120 : above ? 22 : nextRow(lane, height);
    const entry = {id: node.key, node, parent: parent.id, primary, column: lane, y, height, above,
      railIndex: lane.sources++};
    cards.push(entry);
    enqueue(entry);
  }

  // Keep the real feature layout stable while switching the phase attachments.
  for (const entry of cards.slice(1)) {
    for (const item of attachments.get(entry.id) ?? []) {
      const height = 84;
      cards.push({
        id: item.id, node: entry.node, parent: item.parent ?? entry.id, primary: false,
        column: entry.column, y: nextRow(entry.column, height), height, item, railIndex: entry.railIndex,
      });
    }
  }
  // Reserve lanes for every visible feature source, so switching phase never moves the trunk.
  for (const [index, lane] of columns.entries()) {
    const clearance = 12 + TRACK_SPACING * (lane.sources - 1);
    if (index === 0) lane.x = Math.max(26, clearance + 8);
    else {
      const previous = columns[index - 1];
      lane.x = previous.x + previous.width + Math.max(index === 1 ? 45 : 40, clearance + 14);
    }
  }

  const byId = new Map(cards.map(card => [card.id, card]));
  const tracks = new Map();
  for (const to of cards) {
    const from = byId.get(to.parent);
    if (from && to.column.index > from.column.index + 1 && !tracks.has(from.id)) {
      tracks.set(from.id, tracks.size);
    }
  }
  // Grow the open band below the upper exceptions whenever long main routes need more tracks.
  const lift = TRACK_SPACING * Math.max(0, tracks.size - 1);
  for (const entry of cards) {
    if (!entry.above) entry.y += lift;
  }
  return {cards, byId, tracks};
}

function adjacentRows(from, to) {
  const gap = to.y >= from.y ? to.y - from.y - from.height : from.y - to.y - to.height;
  return gap >= 0 && gap <= 24;
}

function connector(from, to, tracks) {
  const fromX = from.column.x;
  const toX = to.column.x;
  const fromMiddle = from.y + from.height / 2;
  const toMiddle = to.y + to.height / 2;
  if (from.column === to.column) {
    if (adjacentRows(from, to)) {
      const x = toX + to.column.width / 2;
      const start = to.y >= from.y ? from.y + from.height : from.y;
      const y = to.y >= from.y ? to.y : to.y + to.height;
      return {path: "M " + x + " " + start + " V " + y, x, y};
    }
    // Each source has a separate rail, so different attachments can be traced past the trunk.
    const rail = toX - 12 - TRACK_SPACING * from.railIndex;
    return {path: "M " + fromX + " " + fromMiddle + " H " + rail + " V " + toMiddle + " H " + toX,
      x: toX, y: toMiddle};
  }
  const gap = toX - (fromX + from.column.width);
  if (to.column.index === from.column.index + 1) {
    const start = fromX + from.column.width;
    const middle = start + gap / 2;
    return {path: "M " + start + " " + fromMiddle + " C " + middle + " " + fromMiddle + ", " +
      middle + " " + toMiddle + ", " + toX + " " + toMiddle, x: toX, y: toMiddle};
  }
  const start = fromX + from.column.width / 2;
  const end = toX + to.column.width / 2;
  const track = 108 + TRACK_SPACING * tracks.get(from.id);
  return {path: "M " + start + " " + from.y + " V " + track + " H " + end + " V " + to.y, x: end, y: to.y};
}

function makeSvg(name, attributes) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  return node;
}

export function mountCanvas(ui) {
  const {viewport, world, connections, tree} = ui;
  const layer = ui["canvas-layer"];
  const controls = new Map();
  let bounds = {width: 760, height: 290};
  let zoom = 1;
  let offset = 0;
  let drag = null;

  function drawerOverlap() {
    if (ui["detail-drawer"].hidden || viewport.offsetWidth < 540) return 0;
    const view = viewport.getBoundingClientRect();
    const drawer = ui["detail-drawer"].getBoundingClientRect();
    return Math.max(0, Math.min(view.right, drawer.right) - Math.max(view.left, drawer.left));
  }

  function paint() {
    const scaledWidth = bounds.width * zoom;
    const overlap = drawerOverlap();
    offset = Math.max(0, (viewport.clientWidth - scaledWidth) / 2);
    // CSS fills unused space without feeding scrollbar-dependent client sizes back into layout.
    const worldWidth = overlap ? Math.max(viewport.offsetWidth, scaledWidth) + overlap : scaledWidth;
    world.style.width = Math.ceil(worldWidth) + "px";
    world.style.height = Math.ceil(bounds.height * zoom) + "px";
    layer.style.transform = "translateX(" + offset + "px) scale(" + zoom + ")";
    const hasNodes = controls.size > 0;
    ui["zoom-label"].textContent = Math.round(zoom * 100) + "%";
    ui["zoom-out"].disabled = !hasNodes || zoom <= MIN_ZOOM;
    ui["zoom-in"].disabled = !hasNodes || zoom >= MAX_ZOOM;
    ui.fit.disabled = !hasNodes;
  }

  function fit(initial = false) {
    if (!controls.size) return;
    const scale = Math.min((viewport.clientWidth - 24) / bounds.width, (viewport.clientHeight - 20) / bounds.height);
    zoom = Math.max(initial ? 0.65 : MIN_ZOOM, Math.min(1, scale));
    paint();
    viewport.scrollTo(0, 0);
  }

  function adjustZoom(delta) {
    const middleX = viewport.clientWidth / 2;
    const middleY = viewport.clientHeight / 2;
    const x = (viewport.scrollLeft + middleX - offset) / zoom;
    const y = (viewport.scrollTop + middleY) / zoom;
    zoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Math.round((zoom + delta) * 100) / 100));
    paint();
    viewport.scrollTo(x * zoom + offset - middleX, y * zoom - middleY);
  }

  ui["zoom-out"].addEventListener("click", () => adjustZoom(-0.1));
  ui["zoom-in"].addEventListener("click", () => adjustZoom(0.1));
  ui.fit.addEventListener("click", () => fit());
  new ResizeObserver(paint).observe(viewport);

  viewport.addEventListener("pointerdown", event => {
    if (event.button !== 0 || event.pointerType === "touch" ||
        event.target.closest(".canvas-card, button, a")) return;
    drag = {id: event.pointerId, x: event.clientX, y: event.clientY,
      left: viewport.scrollLeft, top: viewport.scrollTop};
    viewport.focus({preventScroll: true});
    viewport.setPointerCapture(event.pointerId);
    viewport.classList.add("dragging");
    event.preventDefault();
  });
  viewport.addEventListener("pointermove", event => {
    if (drag?.id === event.pointerId) {
      viewport.scrollTo(drag.left + drag.x - event.clientX, drag.top + drag.y - event.clientY);
    }
  });
  function endDrag(event) {
    if (drag?.id !== event.pointerId) return;
    drag = null;
    viewport.classList.remove("dragging");
  }
  for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) viewport.addEventListener(name, endDrag);

  function render(nodes, attachments, build, tone, {reset = false, emptyText = ""} = {}) {
    tree.replaceChildren();
    connections.replaceChildren();
    controls.clear();
    const empty = ui["canvas-empty"];
    empty.hidden = nodes.length > 0;
    empty.textContent = nodes.length ? "" : emptyText;
    world.hidden = !nodes.length;
    if (!nodes.length) {
      paint();
      return;
    }
    const {cards, byId, tracks} = placeCards(nodes, attachments);
    const faces = document.createDocumentFragment();
    const paths = document.createDocumentFragment();
    bounds = {width: 760, height: 290};
    for (const entry of cards) {
      const {face, toggle} = build(entry);
      const box = document.createElement("div");
      box.className = "canvas-card";
      Object.assign(box.style, {left: entry.column.x + "px", top: entry.y + "px",
        width: entry.column.width + "px", height: entry.height + "px"});
      face.dataset.cardId = entry.id;
      box.append(face);
      if (toggle) box.append(toggle);
      faces.append(box);
      controls.set(entry.id, {face, entry});
      bounds.width = Math.max(bounds.width, entry.column.x + entry.column.width + 40);
      bounds.height = Math.max(bounds.height, entry.y + entry.height + 28);
      if (entry.parent) {
        const {path, x, y} = connector(byId.get(entry.parent), entry, tracks);
        const edge = makeSvg("path", {d: path, "data-edge-from": entry.parent, "data-edge-to": entry.id,
          class: entry.primary ? "main-edge" : "branch-edge", "data-tone": tone(entry.node.iteration)});
        paths.append(edge, makeSvg("circle", {cx: x, cy: y, r: 2.4, "data-tone": tone(entry.node.iteration)}));
      }
    }
    const trunk = document.createElement("span");
    trunk.className = "trunk-label";
    trunk.textContent = "业务流程 / 主干";
    const firstMain = cards.find(entry => entry.node && entry.primary);
    trunk.hidden = !firstMain;
    if (firstMain) {
      trunk.style.left = firstMain.column.x + "px";
      if (firstMain.column.aboveUsed) trunk.style.top = firstMain.y + firstMain.height + 8 + "px";
    }
    tree.append(trunk, faces);
    connections.setAttribute("width", bounds.width);
    connections.setAttribute("height", bounds.height);
    connections.append(paths);
    if (reset) fit(true);
    else paint();
  }

  function reveal(id) {
    const card = controls.get(id)?.entry;
    if (!card) return;
    const width = viewport.clientWidth - drawerOverlap();
    const height = viewport.clientHeight;
    const left = card.column.x * zoom + offset;
    const right = left + card.column.width * zoom;
    const top = card.y * zoom;
    const bottom = top + card.height * zoom;
    if (left < viewport.scrollLeft) viewport.scrollLeft = left - 12;
    else if (right > viewport.scrollLeft + width - 12) viewport.scrollLeft = right - width + 12;
    if (top < viewport.scrollTop) viewport.scrollTop = top - 12;
    else if (bottom > viewport.scrollTop + height - 12) viewport.scrollTop = bottom - height + 12;
  }

  function select(key) {
    for (const {face} of controls.values()) {
      if (face.dataset.nodeKey) face.setAttribute("aria-pressed", face.dataset.nodeKey === key);
    }
  }

  return {render, reveal, select, refresh: paint, control: id => controls.get(id)?.face};
}
