/* Vite 配置：开发服务器监听 5173 并将 /api 代理到本地 uvicorn(:8000)，与 nginx 生产反代行为一致；
   构建输出到 dist（不提交构建制品）。 */
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    // 开发/本地真实入口下前端相对路径 /api 请求由 Vite 转发到后端，避免浏览器跨域
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
  },
});
