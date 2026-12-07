import {matchedFact} from "./trace-summary.js";

const active = new WeakMap();
const verificationStatus = {
  not_ready: "尚未满足实测前置条件。",
  not_run: "所选版本尚无独立实测结果。",
  passed: "所选版本的独立实测已通过。",
  stale: "已有实测不再适用于所选版本。",
  pending: "所选版本仍待对账。",
  unknown: "实测结果尚待确认。",
  blocked: "实测推进受阻。",
  failed: "所选版本的实测未通过。",
  assertion_failed: "所选版本有实测断言失败。",
  environment_blocked: "实测受环境阻塞。",
  not_applicable: "此截点不适用实测。",
  unreadable: "实测结果暂不可读。",
};
let factsRequest;

function readFacts() {
  factsRequest ??= fetch("/assets/trace-facts.json").then((response) => {
    if (!response.ok) throw new Error("摘要不可读");
    return response.json();
  }).catch(() => {
    factsRequest = undefined;
    return null;
  });
  return factsRequest;
}

function shortText(...sources) {
  const value = sources.find((source) => typeof source === "string" && source.trim());
  if (!value) return "";
  const words = Array.from(value.trim().replace(/\s+/g, " "));
  return words.length > 132 ? words.slice(0, 131).join("") + "…" : words.join("");
}

function evidenceSources(trace) {
  const {scope, versions: {selected}} = trace;
  return [["design", "设计"], ["candidate", "候选"], ["test", "实测"]].flatMap(([key, label]) => {
    const ref = selected[key];
    if (!ref?.project || !ref.spec || !Number.isSafeInteger(ref.event) || ref.event < 1) return [];
    const outside = ref.project !== scope.project || ref.spec !== scope.spec;
    return [`${label} #${ref.event}${outside ? `（${ref.project}/${ref.spec}）` : ""}`];
  });
}

function evidenceDetails(trace, fact, planning) {
  const {nodes, state} = trace.graph;
  const node = (kind) => nodes.find((entry) => entry.kind === kind);
  const decision = node("decision");
  const design = node("design");
  const task = nodes.find((entry) => entry.kind === "task" && entry.state === "completed"
    && (entry.rationale || entry.text));
  const candidate = node("candidate");
  const test = node("test");
  const stage = ["not_ready", "not_run"].includes(state) ? planning : "";
  const verdict = stage ? `${stage}，所选版本尚无独立实测结果。`
    : verificationStatus[state] || "实测状态待核对。";
  const testObservation = test?.state === state ? test.text : "";
  const verification = shortText(fact?.observation, testObservation);
  const gaps = [fact?.activity?.gap,
    ...(trace.coverage?.gaps || []).map((gap) => gap.reason),
    ...(design?.gaps || []).map((gap) => gap.reason),
    ...(stage ? [] : (test?.gaps || []).map((gap) => gap.reason)),
  ].filter((gap) => typeof gap === "string" && gap.trim()).map((gap) => gap.trim().replace(/\s+/g, " "));
  return {
    headline: shortText(fact?.headline),
    entries: [
      ["设计依据", shortText(fact?.rationale, decision?.rationale, design?.rationale,
        design?.values?.["旧设计原文"]) || (design ? "已登记设计，暂无同版设计取舍摘要。" : "尚未登记同版设计。")],
      ["实现", shortText(fact?.implementation, task?.rationale, task?.text, candidate?.rationale)
        || (candidate ? "已登记同版候选，暂无实现方式摘要。" : "尚未查到同版实现候选。")],
      ["验证", verification ? `${verdict} ${verification}` : verdict],
    ],
    gaps: [...new Set(gaps)],
    sources: evidenceSources(trace),
  };
}

function renderDetails(panel, element, details) {
  const wasExpanded = panel.querySelector(".coverage-evidence-gap-group")?.open;
  const list = element("dl", null, "coverage-evidence-details");
  for (const [label, value] of details.entries) {
    list.append(element("dt", label), element("dd", value));
  }
  panel.replaceChildren(element("h5", "同版证据", "coverage-evidence-title"), list);
  if (details.headline) list.before(element("p", details.headline, "coverage-evidence-headline"));
  if (details.gaps.length) {
    const disclosure = element("details", null, "coverage-evidence-gap-group");
    disclosure.open = Boolean(wasExpanded);
    const summary = element("summary", `证据缺口 · ${details.gaps.length} 条`, "coverage-evidence-gaps-label");
    const gaps = element("ul", null, "coverage-evidence-gaps");
    for (const gap of details.gaps) gaps.append(element("li", gap));
    disclosure.append(summary, gaps);
    panel.append(disclosure);
  }
  if (details.sources.length) {
    panel.append(element("p", `来源　${details.sources.join(" · ")}`, "coverage-evidence-source"));
  }
}

export function renderCoverageEvidence({panel, data, item, element}) {
  active.get(panel)?.abort();
  const request = new AbortController();
  active.set(panel, request);
  panel.classList.add("coverage-evidence");
  panel.setAttribute("aria-live", "polite");
  const showStatus = (message) => panel.replaceChildren(
    element("h5", "同版证据", "coverage-evidence-title"),
    element("p", message, "coverage-evidence-status"),
  );
  const current = () => active.get(panel) === request && !request.signal.aborted
    && panel.isConnected && !panel.closest("[hidden]");
  const {project, spec, cut} = data.scope;
  const ac = item.id;
  const version = data.requirements?.version;
  const planning = data.planningLabel || data.phase?.planning;

  async function load() {
    const query = new URLSearchParams({project, spec, ac, limit: "1"});
    try {
      const response = await fetch("/api/trace?" + query, {signal: request.signal});
      if (!response.ok) throw new Error("追溯不可读");
      const trace = await response.json();
      if (!current()) return;
      const scope = trace.scope;
      if (scope?.project !== project || scope.spec !== spec || scope.ac !== ac || scope.cut !== cut
          || trace.versions?.selected?.requirements?.version !== version) {
        showStatus("返回的证据与所选范围、截点或需求版本不同。请刷新覆盖页后核对。");
        return;
      }
      if (!Array.isArray(trace.graph?.nodes) || !trace.graph.state) throw new Error("证据图不可读");
      renderDetails(panel, element, evidenceDetails(trace, null, planning));
      if (trace.graph.state !== "passed") return;
      const facts = await readFacts();
      if (!current()) return;
      const entry = facts?.[[project, spec, ac].join("/")];
      const fact = entry?.binding ? matchedFact(trace, facts) : null;
      if (fact) renderDetails(panel, element, evidenceDetails(trace, fact, planning));
    } catch {
      if (current()) showStatus("暂时无法读取所选版本的证据。");
    }
  }

  if (project && spec && ac && Number.isSafeInteger(cut) && version) {
    showStatus("正在核对所选版本的证据…");
    void load();
  } else {
    showStatus("当前选择缺少可核对的证据范围或版本。");
  }
  return () => request.abort();
}
