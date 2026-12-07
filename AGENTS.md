# 开发约定

主要使用中文沟通。先读 README，再按需阅读 docs。

修改前明确用户目标和可判定结果。CLI/MCP 共享状态与规则，网页只读。未知、缺失、失败、跳过分别呈现，证据绑定实际版本。恢复前核对现场及待对账请求。

源码在 standalone_workbench，测试在 standalone_workbench_tests。运行数据写入 .workbench 或 .demo，发布文件检查使用 python scripts/check_release.py。

保留已有改动，只修改当前任务相关文件。结论分别说明代码完成、实测范围和发布情况。
