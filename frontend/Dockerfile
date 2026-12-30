# 前端镜像构建文件（两阶段构建）
# 构建阶段：node:20-alpine 安装依赖并执行 npm run build（tsc --noEmit && vite build）产出 dist；
# 运行阶段：nginx:1.27-alpine 仅拷贝 nginx 配置与静态构建产物，不携带 Node 与源码。
FROM node:20-alpine AS build

WORKDIR /app
# 先拷贝依赖清单并用 npm ci 按 package-lock.json 精确安装，利用层缓存
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
# 拷贝构建所需配置与源码（node_modules/dist 等由 .dockerignore 排除）
COPY index.html vite.config.ts tsconfig.json ./
COPY public ./public
COPY src ./src
# 构建生产静态资源到 /app/dist（包含类型检查）
RUN npm run build

FROM nginx:1.27-alpine

# 安装自定义站点配置（SPA 回退、/api/ 反代到 api:8000、gzip 与安全响应头）
COPY nginx.conf /etc/nginx/conf.d/default.conf
# 仅拷贝构建阶段生成的静态产物
COPY --from=build /app/dist /usr/share/nginx/html

# nginx 监听端口，映射到宿主机由 compose 控制（默认 8080:80）
EXPOSE 80
