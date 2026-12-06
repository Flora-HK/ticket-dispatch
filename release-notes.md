# Dispatch Desk v1.0.0

发布日期：2026-12-06

## 发布概览

- 完成 Submitter、Dispatcher、Handler 和 Admin 四类角色的工单协作闭环。
- 支持人工派发与最低活动负载自动派发，并展示候选排名和派发解释。
- 通过乐观并发、幂等写入、确定性锁顺序和数据库约束保护关键写操作。
- 提供只追加审计、脱敏业务时间线和接收人隔离的通知查询。
- 通过持久 Outbox、独立 Worker、租约、退避、死信和重放可靠投递邮件。
- 通过 Bearer SSE 实时推送 `ASSIGNMENT_RECEIVED`，支持持久重放和断线恢复。
- 使用 OpenAPI 快照和生成式 TypeScript 客户端保持前后端契约同步。
- 提供桌面与移动端响应式界面、键盘操作、浅色/深色主题和无障碍扫描。

## 验收结果

- 后端：真实 PostgreSQL 上 `249` 项 pytest 通过。
- 前端：`37` 项 Vitest 通过。
- 端到端：`77` 项 Playwright 通过，`6` 项按配置跳过。
- 静态检查：Ruff、ty、Pyright、Biome、TypeScript 和 Vite build 通过。
- 数据库：Alembic check 通过，无待生成迁移。
- API：`37` 个 OpenAPI operations，契约快照一致。

## 版本范围

v1.0.0 是功能完整、已完成自动化验收的作品集与演示版本。生产安全加固、容量测试、备份恢复验证和密钥生命周期管理不属于本次发布范围。

## 许可证

MIT License。项目基于 FastAPI Full Stack Template 扩展实现。
