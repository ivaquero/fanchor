"""发布入口：读 `$PORT`、绑 `0.0.0.0`，其余交给 uvicorn。

为什么单独一个文件
    发布沙箱只注入一个端口号，也没有进程守护；把「读环境变量 + 绑地址」写死在代码里，
    比在启动命令里拼 `--port $PORT` 稳（后者依赖部署器用 shell 展开变量）。
"""

from __future__ import annotations

import os

import uvicorn  # ty: ignore[import-not-found]

__all__ = ["main"]


def main() -> None:
    port = int(os.environ.get("PORT") or "8000")
    uvicorn.run(
        "server.app:app",
        host="0.0.0.0",  # noqa: S104 —— 反向代理后面只能这样监听
        port=port,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
