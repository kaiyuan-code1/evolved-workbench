# Evolved Workbench

让人看清 AI 从需求到产品的每一步。

Evolved Workbench 是运行在本机的 R2P（Requirement to Product）交付工作台。把需求拆成可判定的验收标准（AC），沿同一条 AC 查看设计、任务、代码候选和测试证据，通过项目树与发光星图理解功能之间的关系。

![示例任务板的需求星图](docs/images/workbench.png)

## 你可以看到什么

- **需求怎样拆分**。项目、功能和 AC 形成可展开的树，共享 AC 保留多个归属。
- **某条 AC 怎样实现**。同屏查看判据、设计理由、参与角色、候选版本与验收结果。
- **谁正在做什么**。接入受支持的本机 Codex 活动采集器后，查看子 Agent 对应的 AC、角色和动作。
- **哪些结果仍可信**。银光表示执行中，金光表示已核对的通过，红光表示失败或阻塞，弱光保留待确认状态。旧版本的通过绑定原版本。
- **中断后从哪里继续**。CLI 和 MCP 共用持久账本，保留稳定请求 ID、冻结原件、检查点和待对账请求。

## 先跑起来

准备 Python 3.12 或更高版本和 Git。从本仓库根目录运行。

```bash
python -B -X utf8 scripts/demo.py
```

命令在 `.demo/` 中创建独立的示例任务板及状态目录，打印一个 `http://127.0.0.1:端口/` 地址。打开后切换到「星图」，点击功能和 AC。用 Ctrl+C 停止服务，再次运行可继续读取同一份示例。

示例包含三个功能、六条正常及异常 AC，内容是公开的教学数据。初始状态为已登记需求，评审、设计和实测由后续实际操作补充。基础服务使用 Python 标准库，前端资源随源码提供。

## 用于自己的项目

安装到独立 Python 环境，随后从任意目录启动。

```bash
python -m venv .venv
# Windows PowerShell
.venv\Scripts\Activate.ps1
# macOS / Linux
source .venv/bin/activate
python -m pip install .
evolved-workbench --store /absolute/path/to/workbench-state preview --port 0
```

在自己的项目目录准备 Git 基线、需求原件和 PRD，再通过 CLI 或 MCP 登记。项目源码与工作台状态分别指定目录。图像附件支持可通过 `python -m pip install ".[images]"` 安装。

[项目接入与启动](docs/getting-started.md) · [CLI、MCP 和 HTTP 接口](docs/interfaces.md) · [架构与数据流](docs/architecture.md)

## 当前范围

当前整理版包含本机只读页面、项目树与星图、逐 AC 追溯、CLI/MCP 共用内核、版本化原件、请求对账及可选桌面采集器。工作台页面通过 HTTP 读取数据，受控写入由 CLI/MCP 完成。

周期需求/设计星图、设计评审回环和跨会话航迹已完成交互原型，完整服务接入列为后续工作。本版面向单用户本机使用。桌面采集依赖 Codex 宿主提供的读取能力，普通终端用户可以独立使用项目登记、追溯和页面功能。[功能状态](docs/status.md)

## 开发

```bash
python -m pip install ".[images]"
python -B -X utf8 -m unittest discover -s standalone_workbench_tests -t . -v
node --test standalone_workbench_tests/coverage-activity.test.mjs standalone_workbench_tests/desktop-watch.test.cjs
python scripts/check_release.py
```

Node.js 仅用于 JavaScript 测试，建议使用 24 LTS。GitHub Actions 配置覆盖 Windows 和 Linux 的 Python 3.12 环境，工作流的执行情况可在上传后的 Actions 页面查看。

[贡献指南](CONTRIBUTING.md) · [安全边界](SECURITY.md) · [依赖说明](THIRD_PARTY.md) · [源码来源](SOURCE.md)
