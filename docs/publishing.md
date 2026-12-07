# GitHub 发布

这份目录可作为一个独立 GitHub 仓库的根。发布准备稿已包含源码、示例、依赖声明、测试、CI 和文档。

上传前检查发布内容。后续选定许可证时，再增加 LICENSE，并同步 README、pyproject.toml 与贡献条款。

```bash
python scripts/check_release.py
python -B -X utf8 -m unittest discover -s standalone_workbench_tests -t . -v
node --test standalone_workbench_tests/coverage-activity.test.mjs standalone_workbench_tests/desktop-watch.test.cjs
```

创建 GitHub 仓库时使用已确认的账号、仓库名和可见性。完成首次源码提交后，将该仓库设置为 origin 并推送。推送后核对远端提交，并在仓库的 Actions 页面查看 CI 的实际结果。

初始版本说明应标识本机使用范围和功能状态。截图使用自带公开示例，演示数据与用户项目各自保存。
