# 系统架构说明

## 1. 总览

研途智策采用前后端分离 + 容器化部署：

- **前端**：React 18 + React Router + Vite，负责学生端和运营控制台页面、交互状态、图表与媒体展示；
- **后端**：FastAPI + SQLAlchemy + Pydantic，提供 JSON API、JWT 认证、任务编排与知识检索；
- **数据**：SQLite（可替换为兼容数据库）+ 可选知识数据目录 + 本地文件目录；
- **模型**：OpenAI 兼容接口适配层，未配置时自动使用本地规则与知识库降级；
- **部署**：Docker Compose 编排 API 与 Nginx/Web 两个容器。

## 2. 认证与权限边界

- 学生登录使用 `yantu_token`，管理员登录使用独立 `yantu_admin_token`；
- 管理端接口要求 `scope=admin`，学生 token 返回 403，未登录返回 401；
- 模型 API Key、数据源账号、Cookie、管理员密码和配置密钥只在服务端内存或数据库密文中使用；
- 前端永远不接收密钥明文；配置接口只返回配置状态与环境变量名。

## 3. 后端分层

| 层 | 目录 | 职责 |
| --- | --- | --- |
| API 路由 | `backend/app/api/routers/` | 客户端、管理员、知识、任务与外部服务接口 |
| 核心 | `backend/app/core/` | 配置、安全、错误、限流与性能设置 |
| 数据层 | `backend/app/db/` | ORM 模型、会话、迁移兼容与查询索引 |
| 知识库 | `backend/app/knowledge/` | 数据加载、校验、检索与热更新 |
| 模型层 | `backend/app/llm/` | 模型工厂、OpenAI 兼容适配、本地 fallback |
| 业务服务 | `backend/app/services/` | 评估、定位、导师、邮件、同步、审计、导入导出等 |

## 4. 主要业务流

### 背景评估与院校定位

1. 学生保存背景档案；
2. 评估服务读取档案并执行规则评分/维度分析；
3. 定位服务结合院校条件、方向匹配与用户目标输出冲刺/匹配/拓展；
4. 结果可保存到数据库，必要时由模型补充解释，但模型失败会回退本地结果。

### 导师匹配与套磁

1. 导师服务读取知识库导师字段和公开主页状态；
2. 匹配服务计算方向、学校与关键词相关性；
3. 邮件服务结合学生项目经历、导师方向与所选模板生成可编辑草稿；
4. 系统不自动发送邮件。

### 信息更新

- 管理员在 `/admin/sync` 选择来源并触发后台任务；
- 任务记录 `running/success/failed` 状态、进度、计数与审计日志；
- 外部请求失败或解析异常时保留旧数据；
- 单站点请求遵守限速、超时与重试边界，绕过登录/验证码/付费墙的请求一律不执行。

## 5. 数据与任务存储

- `users` / `student_profiles`：学生账号与档案；
- `knowledge_sources` / `knowledge_entries`：数据源与知识条目；
- `curated_links`：院校/导师评价与链接；
- `sync_records` / `sync_tasks`：同步历史与计划任务；
- `admission_notices`：夏令营/预推免通知；
- `mentor_sync_*`：导师公开信息抓取任务与候选；
- `audit_logs`：管理员操作审计；
- `feedback_records` / `about_*`：反馈与关于页内容。

## 6. 媒体资源

首页视频由 Vite `publicDir` 提供：

- 源文件：`frontend/public/media/promo/研途智策_UI交互动画宣发_1080P.mp4`；
- 封面：`frontend/public/media/promo/研途智策_UI交互动画宣发_封面.jpg`；
- 浏览器访问路径：由 `import.meta.env.BASE_URL` 拼接 `media/promo/...`，兼容子路径部署；
- `<video>` 设置 `preload=metadata` 与 `poster`，不使用自动播放。

## 7. 安全设计

- 敏感配置字段写入前拦截，日志/审计错误信息统一脱敏；
- 外部 URL 经过协议与域名校验，前端只渲染安全链接；
- 管理接口不返回密钥、Cookie 或 Token 明文；
- `.env`、`data/`、`secrets/`、数据库和上传文件不随公开代码仓库分发。
