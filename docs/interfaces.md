# 接口与调用

工作台提供 CLI、MCP 和只读 HTTP。CLI/MCP 的请求都进入同一个校验与存储内核。

## CLI

```bash
evolved-workbench --store /absolute/path/to/state call request.json
```

`request.json` 使用 UTF-8 JSON。也可把请求通过标准输入传给 `call -`。成功返回 `{"ok":true,"data":...}`，拒绝返回 `{"ok":false,"code":...,"message":...}`。退出码 0 表示请求成功，1 表示实际测试失败，2 表示请求或执行前置条件有误。各 AC 的验收结论要读取具体记录。

| action | 用途 | 主要字段 |
| --- | --- | --- |
| projects | 列出已登记项目 | 无额外字段 |
| register | 登记项目 | project、request_id、data.name、data.repo |
| status | 查询事件、当前 AC 与未决请求 | project，spec 可选 |
| record | 写入阶段记录 | project、spec、request_id、kind、data |
| request | 查询原请求结果 | project、original |
| artifact | 读取冻结原件 | project、sha256 |
| trace | 按 AC 追溯 | project、spec、ac，阶段、角色等可选 |
| resume | 核对交接与现场 | project、spec、handoff |
| reconcile | 对账既有生产者回执 | project、request_id、data.original、data.actor、data.mode |
| impact | 查询 Git 变更影响 | project、spec、origin、base、head |
| check | 执行版本绑定的测试 | project、spec、request_id、data.candidate、data.case、data.actor |

`record.kind` 包含 requirements、review、route、design、task_plan、task_done、candidate、case、handoff、checkpoint 等。字段依记录类型校验，完整定义位于下列文件。

- 阶段、评审、候选及用例的校验在 [workflow.py](../standalone_workbench/workflow.py)。
- 路由、任务计划和输出约束在 [flow.py](../standalone_workbench/flow.py)。
- 请求分发、对账和错误码在 [command.py](../standalone_workbench/command.py)。
- 正常请求与异常反例可以在 [test_core.py](../standalone_workbench_tests/test_core.py) 中查阅。

同一次操作重试沿用稳定 `request_id`。当载荷变化时应使用新的请求 ID。只有发起记录而没有可靠回执时，状态保留未知，先核对现场及原请求。

## MCP

传输方式为 stdio 上的 JSON-RPC，启动命令见[接入说明](getting-started.md)。客户端完成 initialize 后，通过 tools/call 调用 workbench。

```json
{
  "jsonrpc": "2.0",
  "id": 2,
  "method": "tools/call",
  "params": {
    "name": "workbench",
    "arguments": {"action": "status", "project": "my-project", "spec": "SPEC-001"}
  }
}
```

工具 schema 和返回封装以 [mcp.py](../standalone_workbench/mcp.py) 为准。状态目录在进程启动时指定。

## HTTP

`preview` 命令打印 HTTP 基址。请求使用该地址的 `127.0.0.1` 主机和实际端口，页面与静态资源在同源读取。

| 方法 | 路径 | 返回 |
| --- | --- | --- |
| GET | / | 工作台页面 |
| GET | /trace?project=ID&spec=ID&ac=ID | AC 追溯页面 |
| GET | /api/projects | 项目目录 |
| GET | /api/project/ID | 项目树及迭代 |
| GET | /api/coverage?project=ID&spec=ID | 功能与 AC 覆盖关系 |
| GET | /api/activity?project=ID&spec=ID | AC 状态与当前活动 |
| GET | /api/trace?project=ID&spec=ID&ac=ID | 版本化追溯数据 |

数据接口返回 JSON，`HEAD` 可探测同一路径。写入方法返回 405。部分查询支持历史截点和分页，详细允许字段见 [viewer.py](../standalone_workbench/viewer.py)。
