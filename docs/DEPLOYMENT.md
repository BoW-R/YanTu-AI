# 研途智策部署与运维说明

## 1. 前置条件

- Docker Engine 24+ 与 Docker Compose v2；
- 一个可写的 `data/` 目录（用于 SQLite 数据库、上传文件与你自己准备的知识数据）；
- 生产环境建议在反向代理后启用 HTTPS，并限制运营控制台来源 IP（如条件允许）。

## 2. 环境变量

1. 复制模板：`cp .env.example .env`；
2. 生成至少 32 字符的随机 `JWT_SECRET`；
3. 设置 `ADMIN_USERNAME` 与 `ADMIN_PASSWORD`（密码至少 12 位）；
4. 按需配置模型与外部数据源：
   - `LLM_PROVIDER=openai_compatible`、`LLM_API_BASE`、`LLM_API_KEY`、`LLM_MODEL`；
   - `BAOYANWANG_USERNAME` / `BAOYANWANG_PASSWORD` 或 `BAOYANWANG_COOKIE`；
   - `DAOSHISPINGJIA_GITHUB_LOGIN` / `DAOSHISPINGJIA_GITHUB_PASSWORD`（可选，不需要可留空）；
   - 其他同步与页面配置按 `.env.example` 注释填写。

> 不要把 `.env`、Cookie、Token、模型 Key 或真实数据提交到 Git。`.gitignore` 已忽略这些路径，但仍建议在部署前执行 `git status --ignored` 核查。

## 3. Docker Compose 启动

```bash
cp .env.example .env
# 编辑 .env 后执行
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8080/api/health
```

服务说明：

- `api`：FastAPI + Uvicorn，只在 Compose 内部网络暴露 8000；
- `web`：Nginx 提供前端静态文件并反向代理 `/api`，默认映射到宿主机 8080；
- `./data` 挂载到容器 `/app/data`，请提前创建并设置容器用户（uid 10001）可写；
- 首页视频位于 `frontend/public/media/promo/`，构建时复制到 Web 镜像静态目录，通过 `/media/promo/...` 提供。

## 4. 数据目录

```text
data/
  yantu.db              # 运行时自动创建
  knowledge/            # 自行准备的知识数据（可选）
  uploads/              # 关于页二维码等上传文件
```

首次启动时如果知识数据为空，服务仍可正常启动；客户端相关列表会显示空数据或提示运营方补充。请勿从公开仓库复制他人私有数据。

## 5. 反向代理与 HTTPS

建议在 Nginx / Caddy 等反向代理后暴露站点，并保持：

- `/api/` 转发到 `web` 或 `api`；
- `/media/promo/` 允许浏览器直接读取视频与封面；
- 为 `/admin/*` 增加访问控制或双因素保护（如基础设施支持）；
- 设置合理的请求体上限以匹配 `.env` 的 `MAX_REQUEST_BODY_BYTES`。

## 6. 备份与恢复

需要备份 `data/`（至少 `yantu.db`、`knowledge/`、`uploads/`）以及服务器 `.env` 的安全副本。数据库备份可在停止 API 容器后复制，或使用 SQLite 在线备份工具。

恢复时先停止容器，替换 `data/` 内容并确认权限，再重新启动；不要在容器运行时覆盖数据库文件。

## 7. 升级与回滚

```bash
git pull --ff-only
docker compose up -d --build
curl -fsS http://127.0.0.1:8080/api/health
```

升级失败时回滚到上一个已验证的 Git 提交并重建镜像。若涉及数据库结构变更，请先备份数据库再执行升级。

## 8. 常见排查

| 现象 | 排查 |
| --- | --- |
| 容器启动失败 | `docker compose logs api web`，检查 `.env`、数据目录权限与端口占用 |
| 页面显示 API 502 | 确认 `api` 容器健康、Nginx 上游配置与 Compose 网络 |
| 首页视频不播放 | 检查 `frontend/public/media/promo/` 文件是否完整、Nginx 是否可访问 `/media/promo/`、浏览器是否支持 H.264 |
| 未配置模型 | 系统会降级为本地规则，不影响基本启动；在运行配置中设置模型后生效 |
| 同步接口 401/403 | 学生 token 不能访问管理接口；请先登录管理员账号 |
| 审计或错误信息包含异常 | 检查凭证脱敏配置；不要把日志直接发布到公开渠道 |

## 9. 安全上线清单

- [ ] `.env` 权限限制为 600，未提交到 Git；
- [ ] `JWT_SECRET`、管理员密码、模型 Key、保研信息网账号均已设置为独立强凭据；
- [ ] `data/`、`backups/`、`secrets/` 未进入版本控制；
- [ ] HTTPS 已启用，管理端入口可限制来源；
- [ ] 健康检查通过，首页视频与 `/media/promo/` 可访问；
- [ ] 如需外部数据更新，先在测试环境验证凭证、限速、失败保留旧数据与审计记录。
