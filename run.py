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
    # 代理头默认只信本机：`forwarded_allow_ips="*"` 会让任何直连客户端都能伪造
    # X-Forwarded-For 污染访问日志。平台反代不在本机时由部署者显式给出代理地址
    # （`FANCHOR_FORWARDED_ALLOW_IPS=10.0.0.0/8` 或 `*`）。
    uvicorn.run(
        "server.app:app",
        host="0.0.0.0",  # noqa: S104 —— 反向代理后面只能这样监听
        port=port,
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("FANCHOR_FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )


if __name__ == "__main__":
    main()
