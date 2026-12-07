# 架构与数据流

工作台以项目、Spec、AC 和版本定位记录。业务源码保存在项目自己的 Git 仓库，状态目录保存不可变原件与追加事件，页面按当前选择投影。

```mermaid
flowchart LR
  CLI[CLI JSON 请求] --> Core[共用校验内核]
  MCP[MCP workbench 工具] --> Core
  Core --> Git[业务 Git 项目]
  Core --> Store[SQLite 与冻结原件]
  Core --> Test[隔离检出与测试回执]
  Test --> Store
  Host[授权的宿主活动] --> Collector[桌面采集器]
  Collector --> Activity[活动侧存储]
  Store --> Projection[版本与 AC 投影]
  Activity --> Projection
  Projection --> HTTP[本机只读 HTTP]
  HTTP --> UI[项目树 / 星图 / 追溯]
```

| 模块 | 职责 |
| --- | --- |
| command、workflow、flow | 请求分发，阶段依赖、版本、归属及任务规则 |
| store、gitops | SQLite 账本，原件摘要及 Git 现场核对 |
| runner | 固定测试入口、隔离检出、实际回执 |
| trace、proj、ac_coverage | 按项目、迭代和 AC 提取人可读信息 |
| activity、desktop_activity | 合并验收状态与有时效的 Agent 活动 |
| viewer、web | 只读 HTTP 服务与原生前端 |

请求先保存意图，已有结果可按稳定请求 ID 取回。只有发起而结果未确认时保留未知。恢复核对检查点、Git 状态及未决请求，完整生产者回执可用于对账。

版本、同一候选的独立评审、实际测试与交付记录共同约束可呈现结论。活动中的银光由宿主观察产生，通过的金光由验收记录产生，过期的活动与失效证据分别处理。

桌面采集器属于可选适配层。核心数据入口可从普通 Python CLI 或 MCP 客户端使用，宿主特有的线程 API 由采集器接入。[采集参数](../standalone_workbench/desktop-watch.md)
