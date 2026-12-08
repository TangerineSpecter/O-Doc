# 小橘文档 (O-Doc) 🍊

[![版本](https://img.shields.io/badge/version-1.7.11-blue.svg)](https://github.com/TangerineSpecter/O-Doc)
[![许可证](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](frontend_react/LICENSE)

O-Doc 是基于 Django、React 和 PostgreSQL 的自部署知识管理与 AI 工作台。它支持文集、Markdown 文章、闪念、白板和日记，也提供知识库问答、Agent、图片文集及专题研究工具。

## 常用入口

| 要做什么 | 去哪里 |
| --- | --- |
| 本地开发、纯前端 Mock、首次安装或更新 | [部署与更新指南](docs/部署与更新指南.md) |
| 找业务规则、接口或代码入口 | [文档导航](docs/README.md) |
| 管理多端同步与备份恢复 | [数据同步说明](docs/数据同步逻辑说明.md) |
| 使用 Agent 世界、任务与工具 | [Agent 世界指南](docs/agents/README.md) |
| 查看量化研究、报告与实验 | [量化文集指南](docs/quant/README.md) |

## 本地启动

- 前后端联调使用 `./dev.sh`，默认访问 `http://localhost:43127`。开发数据库使用已有 PostgreSQL 容器。
- 只调试前端使用 `sh dev.sh local`。该模式使用 Mock 数据和独立演示登录，默认打开 Agent 世界。
- 安装所需的 Python 3.11、uv、Node.js 22 与 nvm，以及数据库和端口配置，见[本地开发](docs/部署与更新指南.md#本地开发)。

## 软件界面

> 首页展示
<div align="center">
  <img src="frontend_react/src/doc/image.png" alt="小橘文档界面预览" width="80%" />
  <p><em>小橘文档 - 现代化知识管理界面</em></p>
</div>

> 文集目录
<div align="center">
  <img src="frontend_react/src/doc/image-1.png" alt="小橘文档界面预览" width="80%" />
  <p><em>小橘文档 - 现代化知识管理界面</em></p>
</div>

> 文章详情展示
<div align="center">
  <img src="frontend_react/src/doc/image-2.png" alt="小橘文档界面预览" width="80%" />
  <p><em>小橘文档 - 现代化知识管理界面</em></p>
</div>

## 贡献与许可

开发约定见 [AGENTS.md](AGENTS.md) 和[代码规范](docs/代码规范文档.md)。项目使用 [Apache License 2.0](frontend_react/LICENSE)。
