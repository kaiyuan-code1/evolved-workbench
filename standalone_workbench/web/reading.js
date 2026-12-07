function el(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (className) node.className = className;
  return node;
}

function markdown(source) {
  const body = el("article", undefined, "reading-body");
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  let list = null;
  let paragraph = null;
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    const opener = line.match(/^ {0,3}(\x60{3,}|~{3,})(.*)$/);
    const fence = opener && (opener[1][0] === "~" || !opener[2].includes("\x60")) ? opener : null;
    const heading = line.match(/^\s{0,3}(#{1,6})\s+(.+)/);
    const item = line.match(/^\s*([-+*]|\d+[.)])\s+(.+)/);
    if (item) {
      const tag = /^\d/.test(item[1]) ? "ol" : "ul";
      if (list?.localName !== tag) {
        list = el(tag);
        if (tag === "ol") list.start = parseInt(item[1], 10);
        body.append(list);
      }
      list.append(el("li", item[2]));
      paragraph = null;
      continue;
    }
    list = null;
    if (!line.trim() || fence || heading || /^\s*>/.test(line)) paragraph = null;
    if (fence) {
      const content = [];
      const marker = fence[1];
      while (++i < lines.length) {
        const close = lines[i].match(/^ {0,3}(\x60{3,}|~{3,})[ \t]*$/)?.[1];
        if (close && close[0] === marker[0] && close.length >= marker.length) break;
        content.push(lines[i]);
      }
      body.append(el("pre", content.join("\n"), "artifact-text"));
    } else if (heading) {
      body.append(el("h" + Math.min(6, heading[1].length + 1), heading[2]));
    } else if (/^\s*>/.test(line)) {
      body.append(el("blockquote", line.replace(/^\s*>\s?/, "")));
    } else if (line.trim()) {
      if (!paragraph) {
        paragraph = el("p");
        body.append(paragraph);
      } else paragraph.append(document.createElement("br"));
      paragraph.append(document.createTextNode(line));
    }
  }
  return body;
}

function reviewBody(source) {
  let report;
  try {
    report = JSON.parse(source);
  } catch {
    return null;
  }
  const stages = {requirements: "需求评审", design: "设计评审", implementation: "实现评审"};
  const conclusions = {passed: "已通过", needs_revision: "需修订", needs_clarification: "待澄清"};
  if (!report || typeof report.stage !== "string" || typeof report.conclusion !== "string" ||
      !Object.hasOwn(stages, report.stage) || !Object.hasOwn(conclusions, report.conclusion) ||
      typeof report.reviewer !== "string" || !Number.isInteger(report.round)) return null;
  const body = el("article", undefined, "reading-body");
  body.append(el("h3", conclusions[report.conclusion]),
    el("p", stages[report.stage] + " · 第 " + report.round + " 轮 · " + report.reviewer));
  for (const [key, label] of [["summary", "摘要"], ["rationale", "评审理由"], ["scope", "评审范围"]]) {
    if (typeof report[key] === "string" && report[key].trim()) body.append(el("h4", label), markdown(report[key]));
  }
  if (Array.isArray(report.findings) && report.findings.length) {
    body.append(el("h4", "评审发现"));
    for (const finding of report.findings) {
      if (!finding || typeof finding !== "object") continue;
      const section = el("section");
      section.append(el("h5", [finding.id, finding.severity].filter(value => typeof value === "string" && value).join(" · ") || "评审意见"));
      for (const [key, label] of [["description", "问题"], ["impact", "影响"], ["suggestion", "建议"], ["resolution", "处理"]]) {
        if (typeof finding[key] === "string") section.append(el("p", label + " · " + finding[key]));
      }
      body.append(section);
    }
  }
  return body;
}

export function readableArtifact(source, ref) {
  const review = ref.kind === "review" || ref.label === "独立评审" || ref.label === "评审报告";
  if (source.length <= 100000 && source.split("\n", 4001).length <= 4000) {
    if (review) return reviewBody(source) ?? el("div", source, "reading-text");
    if (/\.(?:md|markdown)$/i.test(ref.path ?? "")) return markdown(source);
  }
  return el("div", source, "reading-text");
}
