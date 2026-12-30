# 研途智策（YanTu-AI）

研途智策的公开代码仓库，包含客户端、运营控制台与后端服务源码。
本仓库只包含可公开的应用源码与示例配置，**不包含密钥、账号、Token、Cookie、运行时数据库以及导师/院校等运营数据**。

## 目录

- `backend/`：FastAPI + SQLAlchemy 后端，包含客户端接口、运营控制台接口、知识库加载与任务服务；
- `frontend/`：React + Vite 客户端与运营控制台；
- `data/`：仅为空的运行时挂载目录，真实数据请自行提供，详见 `data/README.md`。

## 本地启动

1. 复制环境变量模板：`cp .env.example .env`；
2. 按需配置 `JWT_SECRET`、`ADMIN_USERNAME`、`ADMIN_PASSWORD` 以及你自己的模型/数据源配置；
3. 启动后端：`cd backend && python -m uvicorn app.main:app --host 0.0.0.0 --port 8000`；
4. 启动前端：`cd frontend && npm install && npm run dev`。

也可以使用仓库根目录的 `docker compose up -d --build`（需先准备 `.env` 与 `data/`）。

## 说明

运行真实业务前，请自行准备有合法使用权的数据文件与配置；运营数据库、导师/院校知识数据、登录凭据与测试夹具不随本仓库分发。

## 关于页 Star

客户端“关于”页的“一键点个 star”链接指向：

https://github.com/BoW-R/YanTu-AI

## 安全

- `.env`、独立凭证文件、本地 SQLite 数据库与 `data/` 目录默认被 `.gitignore` 忽略；
- 凭证只应通过服务器环境变量或独立未跟踪文件注入，不要写入代码、前端、文档、日志或提交记录；
- 如果发现误提交的凭证，请立即在对应服务商后台吊销并轮换，再清理 Git 历史。
