# 第三方依赖

核心服务使用 Python 标准库，Git 由用户在本机安装。前端使用浏览器原生 DOM、CSS 和 Canvas API，所需脚本随包分发。

Pillow 12.3.0 是可选图像解码依赖，通过 `images` 安装项启用。其代码由 Python 包管理器安装，许可信息以 Pillow 项目公布内容为准。[Pillow](https://pypi.org/project/pillow/12.3.0/) · [Pillow 许可](https://github.com/python-pillow/Pillow/blob/main/LICENSE)

构建使用 setuptools，JavaScript 测试使用 Node.js 自带测试运行器。CI 使用 GitHub 官方 Actions 配置 Python、Node 和源码检出。[setuptools](https://github.com/pypa/setuptools) · [GitHub Python CI](https://docs.github.com/en/actions/tutorials/build-and-test-code/python)
