# 研途智策（YanTu AI）

面向中国大陆本科生（尤其苏州大学本科生）的 **AI 保研规划与申请辅导平台**。平台通过网页帮助学生完成个人背景评估、校内推免政策咨询、院校定位、夏令营与预推免信息查询、导师匹配、套磁邮件草稿撰写，并持续记录保研准备进度。

> 本平台提供规划建议与公开信息整理，**不保证推免资格或录取结果**；所有政策、招生、导师与院校信息请以官方最新文件为准。未配置大模型服务时，系统会自动进入本地规则降级模式；未配置数据源凭证时，同步任务会保留旧数据并给出明确提示。

> 本仓库是公开代码镜像：**不包含**生产密钥、账号、Cookie、Token、运行时 SQLite 数据库、导师/院校/评价等运营数据，也不包含任何私有测试夹具。原始开发仓库与公开代码仓库分离维护。

## 宣传视频

[![研途智策 UI 交互动画宣发视频预览](docs/images/promo-ui-motion-preview.gif)](https://raw.githubusercontent.com/BoW-R/YanTu-AI/main/frontend/public/media/promo/%E7%A0%94%E9%80%94%E6%99%BA%E7%AD%96_UI%E4%BA%A4%E4%BA%92%E5%8A%A8%E7%94%BB%E5%AE%A3%E5%8F%91_1080P.mp4)

> GitHub README 直接展示由 1080P 成片剪辑的动图预览；点击预览图打开完整 45 秒视频。客户端首页内嵌完整 `<video>` 播放器，使用封面作为 poster，点击后按需加载 1080P 视频。

- 完整视频：`frontend/public/media/promo/研途智策_UI交互动画宣发_1080P.mp4`
- 封面：`frontend/public/media/promo/研途智策_UI交互动画宣发_封面.jpg`
- 制作说明：[docs/promo_video/UI交互动画宣发版说明.md](docs/promo_video/UI交互动画宣发版说明.md)

## 核心功能

### 学生客户端

- **登录与注册**：独立学生账号体系，支持中文/英文用户名、资料完善与密码管理；
- **首页**：欢迎语、六个快捷入口、十个常用快捷提问、六项保研进度概览，以及 **UI 交互动画宣发视频**；
- **智能对话**：多轮对话、知识库引用、安全边界提示与本地规则降级；
- **个人背景档案**：教育背景、科研经历、论文发表、项目/实习、竞赛、兴趣方向与目标院校；
- **背景评估**：规则化多维度评估与可视化图表，评估结果可持久化，避免重复消耗模型调用；
- **我的保研进度**：个人简历与各准备环节；
- **苏大政策咨询**：校内推免政策检索、条件核对与来源说明；
- **院校智能定位**：按冲刺 / 匹配 / 拓展给出定性建议；
- **夏令营与预推免查询**：按院校、学院、专业方向、年份与时间筛选；
- **寻找目标导师**：公开导师信息、研究方向、主页与公开联系方式；
- **导师套磁辅导**：结合个人背景与项目经历生成可编辑邮件草稿，不自动发送；
- **知识库中心**：知识条目、导师评价、院校评价、经验分享与公开来源；
- **保研定位社区**：定位投稿列表、投票、点赞、评论与反馈；
- **反馈与关于**：文字/图片反馈、打赏说明、二维码与 GitHub Star 入口。

### 运营控制台

- **概览与监控**：用户、运行、内容与同步指标；
- **知识条目管理**：新增、编辑、隐藏、下架、CSV/XLSX 导入导出；
- **导师评价与院校评价管理**：内置评价、学生评价、私密链接与批量审核；
- **经验分析管理**：知识条目与经验分享外链管理；
- **数据源配置**：保研信息网、导师评价网与手工数据源的配置维护；编辑表单在对应数据源卡片下方内联展开；
- **信息更新**：以「保研信息网」「导师评价网」两大来源组织更新入口，点击来源后展开具体操作；
- **导师公开信息同步**：院校官网导师公开主页抓取、候选审核、导出导入；
- **定位投稿记录**：客户端保研定位投稿与站点反馈回读；
- **运行配置**：模型服务、数据同步、安全配置；密钥只写不读，保存后不回显；
- **审计日志、反馈管理、关于页维护**。

## 信息更新中心

登录运营控制台后进入 `/admin/sync`：

1. **保研信息网**：点击来源卡片展开三个独立项目：
   - 夏令营 / 预推免名录：一键拉取保研信息网公开名录与链接；
   - 经验分享原文链接：从公开文章提取非保研信息网外链；
   - 院校官网政策抓取：抓取政策通知并执行 URL 安全、官方域名、可访问性、内容匹配四类核验。
2. **导师评价网**：点击来源卡片展开评价快照刷新；只使用规则与结构化解析，不调用大模型；支持规则摘要、进度展示、失败保留旧数据与人工维护优先。
3. **更多更新 · 导师公开信息**：从院校官网采集导师公开主页、职称、研究方向与摘要，独立于导师评价网。

所有拉取/同步入口集中在信息更新页；数据源配置页只负责配置维护。

## 技术架构

```text
浏览器
  │
  ▼
[Web 容器：Nginx + React/Vite SPA]
  ├── 静态资源：客户端 / 运营控制台
  ├── 媒体资源：/media/promo/（首页宣发视频与封面）
  └── /api 反向代理
        │
        ▼
[API 容器：FastAPI + Uvicorn]
  ├── 认证与权限：学生 JWT / 管理员 JWT（独立 scope）
  ├── 知识库：知识条目、院校、政策、导师、评价与经验分享
  ├── 服务编排：背景评估、定位、检索、导师匹配、套磁草稿
  ├── 任务系统：信息更新、导师同步、评价同步、导入导出与审计
  ├── 大模型适配：OpenAI 兼容接口 + 本地规则降级
  └── 持久化：SQLite（可替换为兼容数据库）
```

### 目录结构

```text
backend/
  app/
    api/            # 路由层（客户端 / 管理员 / 任务接口）
    core/           # 配置、安全、错误、限流
    db/             # SQLAlchemy 模型与会话
    knowledge/      # 知识数据加载、校验与检索
    llm/            # 大模型适配与本地降级
    services/       # 业务服务、同步编排、邮件、定位、导师等
  Dockerfile
  requirements.txt
frontend/
  src/
    api/            # API 客户端与类型
    components/     # 共用组件与图表
    context/        # 学生/管理员会话
    pages/          # 学生端与 admin 页面
    styles/         # 全局样式
    utils/          # 时间、校验、方向匹配工具
  public/
    favicon.svg
    media/promo/    # 首页宣发视频与海报
  Dockerfile
  nginx.conf
docker-compose.yml
.env.example
data/               # 运行时数据目录（默认不提交）
docs/               # 使用、部署、架构与宣传资料
```

## 快速开始

### Docker Compose（推荐）

前置：Docker Engine 与 Docker Compose v2。

```bash
cp .env.example .env
# 编辑 .env：至少设置 JWT_SECRET（随机长字符串）与 ADMIN_PASSWORD（至少 12 位）
docker compose up -d --build
curl http://127.0.0.1:8080/api/health
```

启动后：

- 学生端：`http://127.0.0.1:8080/login`
- 运营控制台：`http://127.0.0.1:8080/admin/login`
- API 文档：仅在本地开发时建议直接访问后端 `/docs`（生产部署请按需关闭或限制访问）

### 本地开发

前置：Python 3.11+、Node.js 20+、npm。

```bash
cp .env.example .env
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate；Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

另开终端：

```bash
cd frontend
npm install
npm run dev
```

默认 Vite 开发服务器为 `http://localhost:5173`，并将 `/api` 代理到 `http://localhost:8000`。

## 配置与密钥安全

所有配置项见 `.env.example`。关键约定：

- `.env`、`.env.*`（`.env.example` 除外）、`secrets/`、本地数据库与 `data/` 默认已被 `.gitignore` 忽略；
- **模型 API Key、保研信息网账号/Cookie、导师评价网账号、管理员密码、JWT 密钥**只能由服务器环境变量或独立未跟踪凭证文件注入；
- 运营控制台只显示凭证「已配置/未配置」与环境变量名，不回显明文；
- 数据源 `config` 拒绝敏感键；日志、同步记录与审计日志在输出前做脱敏；
- 未配置模型时自动降级为本地规则；未配置数据源凭证时保留旧缓存并明确提示失败原因。

## 数据与隐私边界

本仓库的 `data/` 目录默认只有说明文件，**不随仓库分发任何真实知识数据或运营数据**。部署时请把你自行拥有合法使用权的数据放在 `data/`（或通过环境变量修改路径），例如：

- `data/knowledge/` 下的知识数据文件；
- `data/yantu.db` 运行时数据库；
- 反馈/关于页上传文件等。

详细数据格式见 [docs/DATA_MODEL.md](docs/DATA_MODEL.md)。

## 主要 API 分组

- 客户端：`/api/auth/*`、`/api/home`、`/api/profile`、`/api/services/*`、`/api/chat/*`
- 知识库：`/api/knowledge/*`、`/api/knowledge-hub/*`、`/api/admissions/*`
- 定位与社区：`/api/positioning-hub/*`、`/api/vote-explore/*`
- 运营控制台：`/api/admin/auth/*`、`/api/admin/sources/*`、`/api/admin/sync-*`、`/api/admin/knowledge-*`、`/api/admin/audit-logs`
- 信息更新任务：`/api/admin/admissions/pull`、`/api/admin/crawl/*`、`/api/admin/mentor-sync/*`、`/api/admin/sources/{id}/refresh`
- 健康检查：`/api/health`

## 文档索引

- [客户端使用说明](docs/USER_GUIDE_CLIENT.md)
- [运营控制台使用说明](docs/USER_GUIDE_ADMIN.md)
- [部署与运维说明](docs/DEPLOYMENT.md)
- [系统架构说明](docs/ARCHITECTURE.md)
- [数据模型与自备数据](docs/DATA_MODEL.md)
- [宣传视频说明](docs/promo_video/README.md)
- [使用说明截图目录](docs/images/)
- [UI 交互动画宣发版说明](docs/promo_video/UI交互动画宣发版说明.md)

## 安全

如果你发现本仓库误包含任何敏感信息，请立即在对应服务商后台吊销并轮换该凭证，同时通过 GitHub 私密 Security Advisory 联系维护者，不要公开提交 issue 暴露细节。更多安全边界见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) 与 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)。

## 声明

本项目用于学习、科研规划与信息整理。所有招生、推免、政策与导师信息均以高校官方发布为准；套磁邮件仅生成草稿，不自动发送。请遵守目标网站的使用条款、robots 协议与适用法律法规，不要将系统用于绕过登录、验证码、付费墙或批量滥用外部服务。
