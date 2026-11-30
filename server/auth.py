"""团队邀请码与签名会话：不接第三方登录，一个码 + 一个称呼就能进。

为什么不用云服务登录
    云服务环境三次激活都被拒（`declinedByUser`），浏览器侧没有免密钥入口。团队只有
    十来个人，共享一个邀请码已经够用；身份不进数据库，只用来给历史记录署名。

为什么自己签 cookie
    只依赖标准库：`hmac` 签名 + 过期时间，密钥落在数据目录里（0600），不随代码分发。
    这样重启不要求重新登录，也不需要 Redis 或有状态会话。
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "COOKIE",
    "ENV_CODES",
    "ENV_SECRET",
    "SESSION_TTL",
    "Team",
    "load_team",
]

COOKIE = "anchor_session"
SESSION_TTL = 30 * 24 * 3600
ENV_CODES = "ANCHOR_TEAM_CODES"
ENV_SECRET = "ANCHOR_SECRET"  # noqa: S105 —— 这是环境变量名，不是口令本身
CODE_FILE = "team-codes.json"
SECRET_FILE = "secret.key"  # noqa: S105 —— 密钥文件名

ROOT = Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    """数据目录：历史库、密钥、邀请码文件都放这里，默认仓库下的 `.data/`。"""
    raw = os.environ.get("ANCHOR_DATA_DIR", "").strip()
    base = Path(raw) if raw else ROOT / ".data"
    base.mkdir(parents=True, exist_ok=True)
    return base


@dataclass(frozen=True)
class Team:
    """一套可用的邀请码，加上用来签会话的密钥。"""

    codes: tuple[str, ...]
    secret: bytes

    def matches(self, code: str) -> bool:
        """逐个常数时间比较，避免「对不对」这件事从耗时里漏出去。"""
        given = code.strip()
        if not given:
            return False
        hit = False
        for known in self.codes:
            if hmac.compare_digest(known, given):
                hit = True
        return hit

    def issue(self, name: str) -> str:
        payload = f"{name}|{int(time.time()) + SESSION_TTL}"
        token = _b64(payload.encode("utf-8"))
        return f"{token}.{self._sign(token)}"

    def verify(self, token: str) -> str | None:
        """解出成员名；签名不对或过期都返回 `None`，不给调用方区分理由。"""
        token = (token or "").strip()
        if token.count(".") != 1:
            return None
        body, sig = token.split(".", 1)
        if not hmac.compare_digest(self._sign(body), sig):
            return None
        try:
            payload = _unb64(body).decode("utf-8")
            name, _, expiry = payload.rpartition("|")
            if int(expiry) < int(time.time()):
                return None
        except (ValueError, UnicodeDecodeError):
            return None
        return name or None

    def _sign(self, body: str) -> str:
        mac = hmac.new(self.secret, body.encode("utf-8"), hashlib.sha256)
        return mac.hexdigest()[:32]


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _codes_from_env() -> tuple[str, ...]:
    raw = os.environ.get(ENV_CODES, "")
    parts = [p.strip() for p in raw.replace(";", ",").split(",")]
    return tuple(p for p in parts if p)


def _codes_from_file() -> tuple[str, ...]:
    path = data_dir() / CODE_FILE
    if not path.is_file():
        legacy = ROOT / "data" / CODE_FILE
        path = legacy if legacy.is_file() else path
    if not path.is_file():
        return ()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    if isinstance(data, dict):
        data = data.get("codes") or []
    return tuple(str(c).strip() for c in data if str(c).strip())


def _secret() -> bytes:
    """优先环境变量；否则读/建数据目录里的密钥文件（权限 0600）。"""
    raw = os.environ.get(ENV_SECRET, "").strip()
    if raw:
        return raw.encode("utf-8")
    path = data_dir() / SECRET_FILE
    if path.is_file():
        saved = path.read_bytes()
        if len(saved) >= 16:
            return saved
    key = secrets.token_bytes(32)
    path.write_bytes(key)
    # Windows 上 chmod 语义有限，设不上也不该让服务起不来
    with contextlib.suppress(OSError):
        path.chmod(0o600)
    return key


def load_team() -> Team | None:
    """没配任何邀请码时返回 `None`：登录关闭，接口一律 503 而不是放行。"""
    codes = _codes_from_env() or _codes_from_file()
    if not codes:
        return None
    return Team(codes=codes, secret=_secret())
