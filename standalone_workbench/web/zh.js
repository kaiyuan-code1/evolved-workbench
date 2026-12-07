// Exact display translations for the local acceptance projects.
const labels = new Map([
  [
    "A data change reroutes the affected report owner",
    "数据变更后，将受影响的报表交回对应负责人"
  ],
  [
    "A registered Git candidate",
    "已登记的 Git 候选版本"
  ],
  [
    "Actual assertion failure",
    "真实断言失败"
  ],
  [
    "Actual environment block",
    "实际环境阻塞"
  ],
  [
    "Actual outstanding result",
    "结果尚未返回"
  ],
  [
    "Change the export button",
    "修改导出按钮"
  ],
  [
    "Continuation of the earlier feature",
    "延续原有功能"
  ],
  [
    "Cross-Spec origin",
    "跨 Spec 来源"
  ],
  [
    "Deliver independent order help",
    "独立交付订单帮助"
  ],
  [
    "Do not pass an unfinished test",
    "未完成的测试不能记为通过"
  ],
  [
    "Executing the frozen observation",
    "执行已冻结的观察用例"
  ],
  [
    "Explicit continuation",
    "明确接续旧功能"
  ],
  [
    "Feature carried into another Spec",
    "功能接续到另一份 Spec"
  ],
  [
    "First criterion",
    "初始判据"
  ],
  [
    "First grown feature check",
    "新增功能的初版检查"
  ],
  [
    "Follow the shared order resource",
    "跟踪共享订单资源"
  ],
  [
    "Handoff Alpha",
    "交接 Alpha"
  ],
  [
    "Handoff Beta",
    "交接 Beta"
  ],
  [
    "Independent repeated local feature ID",
    "局部编号相同的独立功能"
  ],
  [
    "Initial feature",
    "初始功能"
  ],
  [
    "Keep independent local IDs separate",
    "区分彼此独立的局部编号"
  ],
  [
    "Keep project scope separate",
    "保持各项目的范围隔离"
  ],
  [
    "Late result",
    "晚到结果"
  ],
  [
    "Late-result observation",
    "观察晚到结果"
  ],
  [
    "Missing owner",
    "缺少负责人"
  ],
  [
    "Missing test case",
    "缺少测试用例"
  ],
  [
    "New child feature",
    "新增子功能"
  ],
  [
    "Observe the baseline committed value",
    "读到基线提交中的值"
  ],
  [
    "Observe the revised committed fixture value",
    "读到修订后样例的提交值"
  ],
  [
    "Observed states",
    "已观察到的状态"
  ],
  [
    "Original same-SHA case",
    "相同 SHA 的原始用例"
  ],
  [
    "Other Spec scope",
    "另一份 Spec 的范围"
  ],
  [
    "Parent before growth",
    "新增子功能前的父功能"
  ],
  [
    "Preserve the missing case",
    "保留缺少用例的状态"
  ],
  [
    "Preserve the missing owner",
    "保留缺少负责人的状态"
  ],
  [
    "Record the frozen result after its release",
    "结果放出后登记已冻结的回执"
  ],
  [
    "Record the original matching observation",
    "登记原先相符的观察结果"
  ],
  [
    "Repeated local ID in another project",
    "另一项目中重复的局部编号"
  ],
  [
    "Repeated project local ID",
    "项目内重复的局部编号"
  ],
  [
    "Require an actual real test",
    "需要实际运行真实测试"
  ],
  [
    "Resume the exact Alpha candidate and case",
    "按原候选和用例接续 Alpha"
  ],
  [
    "Resume the exact Beta candidate and case",
    "按原候选和用例接续 Beta"
  ],
  [
    "Retain environment evidence separately",
    "单独保留环境证据"
  ],
  [
    "Retain product assertion failure evidence",
    "保留产品断言失败的证据"
  ],
  [
    "Retain the initial stable identity",
    "沿用初始稳定标识"
  ],
  [
    "Retry a skipped order after response loss",
    "响应丢失后重试跳过订单"
  ],
  [
    "Revised grown feature check",
    "新增功能的修订检查"
  ],
  [
    "Revised same-SHA case",
    "相同 SHA 的修订用例"
  ],
  [
    "Same SHA evidence",
    "相同 SHA 的证据"
  ],
  [
    "Stub only",
    "仅有替身测试"
  ],
  [
    "The browser recovers the first persisted result.",
    "浏览器恢复首次持久保存的结果。"
  ],
  [
    "The exact help text is ready without waiting for migration.",
    "无需等待迁移即可交付准确的帮助文案。"
  ],
  [
    "The export button is #1d7653 and cancel remains #374151.",
    "导出按钮为 #1d7653，取消按钮仍为 #374151。"
  ],
  [
    "Updated criterion",
    "更新后的判据"
  ],
  [
    "Use the ancestor criterion",
    "采用祖先功能的判据"
  ],
  [
    "Use the earlier feature identity",
    "沿用较早的功能标识"
  ],
  [
    "Use the original criterion",
    "使用原始判据"
  ],
  [
    "Use the replacement independent case",
    "使用替换后的独立用例"
  ],
  [
    "Use the revised criterion",
    "使用修订后的判据"
  ],
  [
    "an isolated Git repository with its sample baseline",
    "含样例基线的隔离 Git 仓库"
  ],
  [
    "running the configured independent case",
    "运行已配置的独立用例"
  ]
]);

export function localized(text) {
  return labels.get(text) ?? text;
}
