# 后端镜像构建文件（单阶段：python:3.11-slim）
# 构建上下文为 backend/；应用源码位于 /app/app，容器内以非 root 用户 app(uid 10001) 运行。
# 数据目录 /app/data 由 docker-compose.yml 挂载宿主机 ./data，SQLite 数据库与知识库均在此目录。
FROM python:3.11-slim

# 运行环境变量：不写字节码、日志实时输出、不缓存 pip 包；
# 默认数据路径指向容器内 /app/data，实际部署由 compose environment 覆盖；CORS 默认为空（经 nginx 同源反代）。
# 本轮新增的 FEISHU_*、BAOYANWANG_*、VOTE_SITE_*、ADMIN_USERNAME/ADMIN_PASSWORD、SYNC_*、CONTACT_VISIBILITY
# 等配置均由 compose env_file 从服务器 .env 注入，镜像与代码中不内置任何真实凭证；未配置时走明确降级提示。
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATABASE_URL=sqlite:////app/data/yantu.db \
    KNOWLEDGE_DIR=/app/data/knowledge \
    CORS_ORIGINS=

WORKDIR /app

# 创建非 root 运行用户 app（uid 10001）并预建数据目录与属主，降低容器权限风险
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app \
    && mkdir -p /app/data /app/data/knowledge \
    && chown -R app:app /app

# 先安装固定版本依赖以利用构建层缓存（requirements.txt 中的依赖版本均为显式固定）
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# 拷贝应用源码（测试、缓存与本地数据库由 .dockerignore 排除）
COPY app /app/app

# 切换为非 root 用户运行
USER app

# 容器内监听端口；仅在 compose 网络内暴露，由 web 容器 nginx 代理 /api/
EXPOSE 8000

# 容器健康检查：请求健康接口（返回 db/knowledge/llm 状态，不含密钥）
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"

# 生产启动命令：uvicorn 加载 FastAPI 应用
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
