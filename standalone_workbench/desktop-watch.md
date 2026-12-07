# 本机桌面活动采集

工作台按项目、Spec 和当前需求版本读取宿主活动。已经有原生受控派发回执的任务由采集器自动发现。派发新子 Agent 时，派发器从任务计划交给 `prepare(plan)` 项目范围内的 AC、任务、角色、动作和真实父回合。它登记任务，取得本机派发标识并确认观察基线。执行者不需要填写日志。

在有权读取本地线程的 Codex Code Mode 中加载一次当前工作区内的脚本。以下 `program` 是包含 `standalone_workbench/` 的程序目录，`store` 是与页面一致的本机账本目录。

```javascript
const body = await tools.exec_command({
  workdir: program,
  cmd: "Get-Content -Raw -Encoding utf8 standalone_workbench/desktop-watch.cjs",
  max_output_tokens: 10000,
});
if (body.exit_code !== 0) throw new Error("本机采集器加载失败");
const bundle = {exports: {}};
Function("module", "exports", body.output)(bundle, bundle.exports);
const observer = bundle.exports.workbenchObserver({tools, program, store, project, spec});
const ticket = await observer.prepare(plan);
text(ticket.task_name);
```

已有派发器调用本机 `spawn_agent` 时，使用返回的 `task_name` 作为真实子任务名。父子层级、唯一派发路径和子回合由脚本核对。用于显示的姓名会去除派发标识。沿用既有线程或原生调度的任务走工作台的当前可信派发回执。

宿主报告单个父回合超出读取上限时，采集器从本机 Codex 索引定位已登记的父线程，仅读取对应回合和路径的原生派发回执。子 Agent 的活跃状态仍须由该实例当前的宿主读回确认。每个实例沿用自己的观察时间。

在执行器的持续采集调用中运行 `await observer.watch()`。它默认每六秒复查，收到全部终态回执后结束。下一批任务从同一入口启动；只要执行器保有读取权限，追踪期间无需模型轮询。采集阶段仅保存真实实例、时间和阶段，不保留会话正文。结束执行器或失去读取权限后，网页保留仍然可核对的验收结论，过期的人名会在 45 秒新鲜度窗口后消失。

`plan` 包含 `version`、`parent`、`parent_turn`、`path`、`task`、`role`、`action`、`acs`。同一任务重试会取得同一派发标识，真正的新尝试可填写不同的 `attempt`。一次派发覆盖多条 AC 时一并传入。浏览器点击姓名即可查看这次执行对应的每条 AC。
