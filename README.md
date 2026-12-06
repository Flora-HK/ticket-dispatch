# Dispatch Desk

**面向团队协作的工单派发与处理平台。**

从请求提交、分诊派发、处理确认到审计追溯，Dispatch Desk 为提交人、派单员、处理人和管理员提供了一条完整、可追踪的业务闭环。

![Version](https://img.shields.io/badge/version-v1.0.0-2563eb?style=flat-square)
![Backend](https://img.shields.io/badge/backend-FastAPI-0f766e?style=flat-square)
![Frontend](https://img.shields.io/badge/frontend-React%20%2B%20TypeScript-7c3aed?style=flat-square)
![Database](https://img.shields.io/badge/database-PostgreSQL-336791?style=flat-square)

![Dispatch Desk 总览](frontend/playwright/screenshots/overview-chromium.png)

## 项目简介

Dispatch Desk 解决的不是单纯的数据录入问题，而是团队工单流转中的完整协作过程：

- 谁应该处理这张工单，以及为什么选择这个人；
- 多名派单员同时操作时，如何避免重复派发和版本覆盖；
- 请求被接受、拒绝、重新派发或完成时，状态如何保持一致；
- 处理完成后，团队如何查看时间线、通知和审计记录；
- 新派发到达时，处理人如何无需刷新页面立即收到通知。

系统采用角色化工作区，并通过统一 API 契约连接前后端。

## 核心能力

| 能力 | 说明 |
| --- | --- |
| 工单全生命周期 | 创建、编辑、派发、接受、拒绝、完成、关闭和重开 |
| 智能负载派发 | 人工指定或按最低活动负载自动选择处理人 |
| 派发解释 | 展示候选排名、当前负载、最近派发和选择结果 |
| 角色权限 | Submitter、Dispatcher、Handler、Admin 多角色组合 |
| 并发一致性 | 版本控制、数据库约束和事务边界共同保护写操作 |
| 幂等写入 | 网络重试和重复请求不会产生重复业务副作用 |
| 审计与时间线 | 关键操作可追溯，并向业务用户展示脱敏事件 |
| 实时通知 | SSE 将新派发通知实时推送给当前处理人 |
| 异步邮件 | 派发通知通过持久 Outbox 和独立 Worker 投递 |
| 响应式界面 | 桌面与移动端均可完成完整派发和处理流程 |

## 产品界面

### 派发工作台与工单详情

| Dispatcher 工作台 | 工单处理页面 |
| --- | --- |
| ![派发工作台](frontend/playwright/screenshots/dispatch-chromium.png) | ![工单详情](frontend/playwright/screenshots/ticket-detail-chromium.png) |

### 通知中心与移动端

| 实时通知 | 移动端总览 |
| --- | --- |
| ![通知中心](frontend/playwright/screenshots/notifications-chromium.png) | <img src="frontend/playwright/screenshots/overview-mobile-chromium.png" alt="移动端总览" width="320"> |

## 技术栈

| 层级 | 技术 |
| --- | --- |
| 后端 | Python 3.14、FastAPI、SQLModel、Pydantic、Alembic |
| 数据与缓存 | PostgreSQL、Redis |
| 认证与安全 | JWT、RBAC、Argon2 / Bcrypt |
| 异步与实时 | 持久 Outbox、邮件 Worker、SSE |
| 前端 | React 19、TypeScript 6、Vite 8 |
| 路由与状态 | TanStack Router、TanStack Query |
| UI | Tailwind CSS 4、Radix UI、Lucide |
| API 客户端 | OpenAPI、`@hey-api/openapi-ts` |
| 测试 | pytest、Vitest、Playwright、axe-core |
| 本地运行 | Docker Compose、Mailpit |

## 系统概览

```mermaid
flowchart LR
    Browser["浏览器"]
    Frontend["React 前端"]
    API["FastAPI /api/v1"]
    DB[(PostgreSQL)]
    Redis[(Redis)]
    Worker["Outbox Worker"]
    SMTP["SMTP"]

    Browser --> Frontend
    Frontend -->|"Bearer JWT + OpenAPI Client"| API
    API --> DB
    API --> Redis
    API -->|"SSE"| Frontend
    DB --> Worker
    Worker --> SMTP
```

系统采用模块化单体架构。FastAPI 同时托管 API 和生产构建后的前端资源，PostgreSQL 保存业务事实，Redis 用于登录限流，独立 Worker 负责异步邮件投递。

## 快速启动

### 环境要求

- Docker Desktop
- Git

推荐使用 Docker 完成首次启动，无需在宿主机配置 Python、Node 或数据库。

### 1. 获取代码并准备配置

```powershell
git clone https://github.com/Flora-HK/ticket-dispatch.git
Set-Location ticket-dispatch
Copy-Item .env.example .env
```

打开 `.env`，至少配置：

```dotenv
PROJECT_NAME=Dispatch Desk
SECRET_KEY=<change-me>
FIRST_SUPERUSER=admin@example.com
FIRST_SUPERUSER_PASSWORD=<change-me>
POSTGRES_PASSWORD=<change-me>
DOMAIN=localhost
```

不要将 `.env` 提交到 Git。

### 2. 构建并启动依赖

```powershell
docker compose build backend worker
docker compose up -d db redis mailpit
docker compose run --rm backend bash scripts/prestart.sh
docker compose up -d backend worker
```

### 3. 打开应用

- 应用与 API：<http://localhost:8000>
- Swagger UI：<http://localhost:8000/docs>
- Mailpit：<http://localhost:8025>

管理员账号使用 `.env` 中的 `FIRST_SUPERUSER` 和 `FIRST_SUPERUSER_PASSWORD`。

### 4. 可选：生成演示数据

```powershell
docker compose run --rm playwright bun run seed:demo
```

脚本会通过真实 API 创建演示 Team、不同角色的账号，以及覆盖派发、处理中、待确认和已关闭等状态的工单。

### 停止服务

```powershell
docker compose down
```

如需保留本地数据库，请勿使用 `docker compose down -v`。

## 本地开发

需要分别运行后端和前端时：

```powershell
uv sync --package app
bun install
```

详细开发说明见：

- [后端开发说明](backend/README.md)
- [前端开发说明](frontend/README.md)

## 质量验证

当前 v1.0.0 验收结果：

| 范围 | 结果 |
| --- | --- |
| 后端 pytest | 249 passed |
| 前端 Vitest | 37 passed |
| Playwright | 77 passed, 6 skipped |
| API 契约 | 37 operations |
| Alembic | 无待生成迁移 |
| Ruff / ty / Pyright | 通过 |
| Biome / TypeScript / Vite build | 通过 |

后端测试使用真实 PostgreSQL，覆盖认证、权限、并发、事务回滚、幂等、Outbox、SSE 和多实例行为；Playwright 覆盖桌面与移动端主业务链。

## 发布状态

v1.0.0 定位为**功能完整、已完成自动化验收的全栈演示版本**，适合作品展示、代码评审和面试演示。

项目采用 [MIT License](LICENSE)，基于 FastAPI Full Stack Template 扩展实现。
