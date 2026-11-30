import { defineConfig } from "vite";

// 前端源码在 web/，构建产物落到 web/dist/，由 FastAPI 在同一端口托管。
//
// 为什么把产物提交进仓库
//   发布沙箱只跑 `pip install` + `python run.py`，没有 Node 工具链。产物入库后，
//   部署命令不用改、也不会因为前端构建失败把站点整挂。代价是改前端必须重新 build，
//   所以闸门里有一道「构建产物与源码一致」：build 之后 web/dist 不允许有未提交改动。
export default defineConfig({
  root: "web",
  base: "/",
  build: {
    outDir: "dist",
    emptyOutDir: true,
    assetsDir: "assets",
    sourcemap: false,
    target: "es2022",
  },
  server: {
    port: 5173,
    // 本地开发：Vite 只负责前端，接口仍走 FastAPI（另开 PORT=8000 python run.py）
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/healthz": "http://127.0.0.1:8000",
    },
  },
});
