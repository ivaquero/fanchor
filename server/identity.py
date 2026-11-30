"""本机身份：一个浏览器随机生成的 id，当作历史记录的归属。

为什么不要邀请码
    这个站点是「拿到链接就能用」的内部工具。邀请码挡的是「陌生人」，但也挡掉了
    「把链接发给自己人就行」的便利；真正在意的是模型额度，而额度现在由使用者
    自己的 Key 承担（见 `server/llm.py`），挡人已经没有意义。

为什么是 uid 而不是登录
    没有第三方登录、没有用户表、没有服务端会话。浏览器第一次打开时生成 16 字节
    随机数存进 `localStorage`，此后每次请求带 `X-Anchor-Uid`。服务端只把它当字符串
    比对，不验证、不签发、不落盘。

⚠️ 这是**弱身份**：任何人拿到别人的 uid 就能读到他的记录；换个浏览器 / 清缓存就
   换了一个身份。内部工具够用，不要拿它当权限边界。
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

__all__ = ["HEADER", "UID_RE", "data_dir", "short", "uid_of"]


class HasHeaders(Protocol):
    """只要读得到 `headers` 就行 —— 本模块因此不依赖 FastAPI 的 `Request`。"""

    @property
    def headers(self) -> Mapping[str, str]: ...


HEADER = "x-anchor-uid"
# 只收小写十六进制：前端用 crypto.getRandomValues 生成，长度 16–64 字符。
UID_RE = re.compile(r"^[0-9a-f]{16,64}$")

ROOT = Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    """数据目录：历史库放这里，默认仓库下的 `.data/`。"""
    raw = os.environ.get("ANCHOR_DATA_DIR", "").strip()
    base = Path(raw) if raw else ROOT / ".data"
    base.mkdir(parents=True, exist_ok=True)
    return base


def uid_of(request: HasHeaders) -> str:
    """取请求头里的 uid；格式不对就当没有 —— 不抛错，调用方自己决定怎么处理。"""
    raw = request.headers.get(HEADER, "").strip().lower()
    return raw if UID_RE.match(raw) else ""


def short(uid: str) -> str:
    """给界面看的短码：`访客 3f9a2c`。空 uid 显示 `访客`。"""
    return f"访客 {uid[:6]}" if uid else "访客"
