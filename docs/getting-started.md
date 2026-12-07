# 接入自己的项目

先用 README 的示例确认页面可用，再连接自己的 Git 项目。推荐 Python 3.12，基础服务的安装命令是 `python -m pip install .`。

## 三个目录

程序安装目录用于运行工作台。业务项目目录保存源码、需求和设计原件。状态目录保存 SQLite 账本、冻结的原件及测试回执。

CLI、MCP 和网页服务应指向同一个状态目录。示例使用仓库里的 `.demo/state`，自有项目可以选择绝对路径。备份时保存状态目录及相关项目源码。

## 登记项目

业务项目应有自己的 Git 根和至少一个基线提交。创建 `register.json`，把 `repo` 改成项目的绝对路径。

```json
{
  "action": "register",
  "project": "my-project",
  "request_id": "my-project-register-v1",
  "data": {
    "name": "我的项目",
    "repo": "/absolute/path/to/my-project"
  }
}
```

Windows 的 JSON 路径可以使用正斜杠，如 `D:/projects/my-project`。在保存请求文件的目录执行。

```bash
evolved-workbench --store /absolute/path/to/workbench-state call register.json
evolved-workbench --store /absolute/path/to/workbench-state preview --port 0
```

预览打印实际地址，用浏览器打开。需要固定端口时使用 `--port 8080`，端口被占用会返回错误。Ctrl+C 可停止服务。

## 登记需求

准备原始请求、PRD 和结构化需求。每个原件引用包含项目 ID、相对项目根的路径和当前文件的 SHA-256。结构包括需求条目、功能、AC，以及前提、触发和期望结果。

可直接参考仓库里的示例结构，`scripts/demo.py` 展示了如何计算原件引用并通过 CLI 登记。[示例需求](../examples/task-board/requirements.json) · [完整示例调用](../scripts/demo.py)

正常 AC 与异常 AC 使用独立 ID。异常 AC 声明 `branch: "exception"`，以 `related_acs` 关联同功能的正常 AC。登记后在页面查看对应功能与判据，再进行独立评审、路由、设计和后续测试。

## MCP

MCP 是由客户端启动的 stdio 进程。将安装了本包的 Python 可执行文件配置为 command，args 指向同一状态目录。

```json
{
  "mcpServers": {
    "workbench": {
      "command": "/absolute/path/to/python",
      "args": [
        "-B", "-X", "utf8", "-m", "standalone_workbench",
        "--store", "/absolute/path/to/workbench-state", "mcp"
      ]
    }
  }
}
```

不同 MCP 客户端的外层配置格式可能不同，启动命令保持一致。初始化后工具名为 `workbench`，参数与 CLI 请求相同。服务实现的协议版本为 `2025-11-25`。

## 常见情况

页面没有项目时，检查 CLI 和 preview 是否使用同一状态目录。星点显示待确认时，打开 AC 查看当前缺少的实际记录。Agent 姓名需要启用受支持的宿主活动采集，采集过期时会显示数据缺口。

中断后先查询 `status` 和原 `request_id`。已经有完整生产者回执的请求可以 `reconcile`，交接点使用 `resume` 核对真实 Git 与待办。[接口说明](interfaces.md) · [桌面采集器](../standalone_workbench/desktop-watch.md)
