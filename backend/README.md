# Backend · Dispatch Desk

FastAPI 后端负责认证、RBAC、登录限流、工单状态机、派发策略、PostgreSQL 事务、幂等、通知、时间线与审计。

项目总览、完整启动流程和测试基线以 [根 README](../README.md) 为准；本文只说明后端目录边界和常用命令。

## 目录职责

| 路径              | 职责                                               |
| ----------------- | -------------------------------------------------- |
| `app/api/routes/`  | HTTP 路由、依赖注入、状态码和 OpenAPI 响应         |
| `app/api/deps.py`  | HTTP 认证依赖、幂等键和角色依赖装配                |
| `app/application/` | ActorContext、Token 解析和可跨传输层复用的身份用例 |
| `app/infrastructure/` | Redis 客户端、登录限流等外部基础设施适配       |
| `app/services/`    | 旧 Service 导入路径的短期兼容外观                  |
| `app/core/`        | 配置、数据库、安全、统一错误、初始化和演示数据     |
| `app/models/`      | SQLModel 表、约束、索引和稳定领域枚举              |
| `app/schemas/`     | API 请求、响应、分页和错误模型                     |
| `app/alembic/`     | PostgreSQL 迁移和 AuditLog 不可变 Trigger          |
| `tests/`           | API、模型、迁移、架构边界、并发和 OpenAPI 测试     |

## 本地运行

以下命令假定已按根 README 完成 Docker、`.env` 和依赖准备。

```powershell
Set-Location E:\Projects\ticket-dispatch
uv sync --package app

Set-Location .\backend
..\.venv\Scripts\python.exe -m alembic upgrade head
..\.venv\Scripts\python.exe app\initial_data.py
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

本地运行前还需启动 Redis：

```powershell
docker compose up -d redis
```

后端地址：

- API：<http://localhost:8000/api/v1>
- Swagger UI：<http://localhost:8000/docs>
- 存活检查：<http://localhost:8000/api/v1/health/live>
- 就绪检查：<http://localhost:8000/api/v1/health/ready>

## 数据库与迁移

数据库固定使用 PostgreSQL。测试库与开发库必须隔离，不能改用 SQLite 替代 PostgreSQL 并发和 Trigger 验证。

创建迁移：

```powershell
Set-Location E:\Projects\ticket-dispatch\backend
..\.venv\Scripts\alembic.exe revision --autogenerate -m "describe_change"
```

升级并检查模型漂移：

```powershell
..\.venv\Scripts\alembic.exe upgrade head
..\.venv\Scripts\alembic.exe check
```

## 关键业务约束

- JWT 不携带角色，授权时从数据库加载最新角色。
- 工单状态只能通过显式 action 接口变化。
- 派发锁顺序为“幂等锁 → Team 建议锁 → Ticket 行锁”。
- 同一 Ticket 最多存在一条 `ASSIGNED` 或 `ACCEPTED` Assignment。
- 关键写请求要求 `Idempotency-Key` 和适用的期望版本。
- 业务写入、通知、审计和幂等结果在同一事务中提交。
- AuditLog 禁止应用修改和删除；数据库 Trigger 是最终边界。
- 业务时间线只输出脱敏摘要，不暴露原始审计 detail。

## 质量门禁

```powershell
Set-Location E:\Projects\ticket-dispatch\backend
..\.venv\Scripts\ruff.exe check app tests
..\.venv\Scripts\ty.exe check --python ..\.venv --project . app
..\.venv\Scripts\pyright.exe --pythonpath ..\.venv\Scripts\python.exe app
..\.venv\Scripts\python.exe -m pytest
..\.venv\Scripts\alembic.exe check
```

OpenAPI 契约快照位于 `tests/contracts/openapi.json`。修改公开 API 后，应同步更新契约测试与前端生成客户端。

## 幂等记录清理

过期幂等记录由外部 Cron 或任务调度器执行，不在 Web 进程内启动后台线程。默认每批
删除 1000 条、单次最多执行 100 批；成功时输出单行 JSON：

```powershell
uv run python -m app.scripts.cleanup_idempotency --batch-size 1000 --max-batches 100
```

容器内使用 one-off 任务：

```powershell
docker compose run --rm backend python -m app.scripts.cleanup_idempotency
```

参数错误退出码为 2，清理失败退出码为 1，便于调度系统告警。

## 邮件 Outbox Worker

派发事务会同步写入 `OutboxEvent`；邮件由独立 Worker 至少一次投递。Compose 启动：

```powershell
docker compose up -d worker
```

本地单次处理一批事件：

```powershell
uv run python -m app.scripts.run_outbox_worker --once
```

查看死信和人工重放：

```powershell
uv run python -m app.scripts.outbox_admin list-dead --limit 50
uv run python -m app.scripts.outbox_admin replay <event-id>
```

Worker 启动时必须具有 `SMTP_HOST` 和 `EMAILS_FROM_EMAIL`。邮件只包含标题、简短消息和
`FRONTEND_HOST` 工单链接，不包含工单正文、评论或审计详情。

## SSE 实时通知

`GET /api/v1/notifications/stream` 使用 Bearer JWT 推送当前用户的新
`ASSIGNMENT_RECEIVED` 通知。支持可选 `Last-Event-ID` 重放、可配置心跳和跨实例数据库轮询。

相关配置：

- `SSE_POLL_INTERVAL_SECONDS`：默认 1 秒
- `SSE_HEARTBEAT_SECONDS`：默认 15 秒
- `SSE_BATCH_SIZE`：默认 100

流请求只在短读事务内访问数据库，不会为连接保留长事务。
