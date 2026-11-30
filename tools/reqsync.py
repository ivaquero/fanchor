"""`server/requirements.txt` 必须等于 `uv.lock` 的导出结果。

为什么要多这一层
    uv 管的是 `pyproject.toml` + `uv.lock`（开发环境，钉死版本）；发布沙箱里只有 pip，
    所以还要一份 `requirements.txt`。两份文件说的是同一件事，靠手写必然漂移：
    升级了依赖却忘了导出，沙箱装到的还是旧版本，本地测试全绿、线上行为不同。

    `pyproject.toml` 是唯一输入，`uv.lock` 是解析结果，`server/requirements.txt`
    是本工具生成的派生物 —— 不要手改，改完跑一次它。

用法（在仓库根执行）：

    python tools/reqsync.py            # 按 uv.lock 重写 server/requirements.txt
    python tools/reqsync.py --check    # 只比对，有漂移退出 1（verify_all 用这个）

没装 uv 时打印说明并以 0 退出：闸门在没装 uv 的机器上不该因为这一层红灯，
但会把「未校验」写在输出里。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "server" / "requirements.txt"
# 与部署命令对应：只导出运行时依赖（dev 组里的 httpx 不该装进沙箱）。
ARGS = ("export", "--frozen", "--no-dev", "--no-hashes")


def _export() -> str | None:
    uv = shutil.which("uv")
    if uv is None:
        return None
    proc = subprocess.run(
        [uv, *ARGS],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise SystemExit(f"uv export 失败：{proc.stderr.strip()}")
    # 头部两行是 uv 自己写的「本文件由谁生成」，保留它，读文件的人才知道别手改。
    return proc.stdout


def main(argv: list[str]) -> int:
    check = "--check" in argv
    text = _export()
    if text is None:
        print("未找到 uv，跳过依赖锁校验（server/requirements.txt 未验证）")
        return 0
    if not text.strip():
        print("uv export 输出为空，拒绝写入空依赖表")
        return 1
    current = TARGET.read_text(encoding="utf-8") if TARGET.is_file() else ""
    if current.replace("\r\n", "\n") == text:
        print(f"{TARGET.relative_to(ROOT)} 与 uv.lock 一致")
        return 0
    if check:
        print(
            f"{TARGET.relative_to(ROOT)} 与 uv.lock 不一致 —— 跑 `python tools/reqsync.py`"
        )
        import difflib

        diff = difflib.unified_diff(
            current.splitlines(),
            text.splitlines(),
            fromfile="requirements.txt（现状）",
            tofile="requirements.txt（uv.lock 导出）",
            lineterm="",
            n=1,
        )
        for line in list(diff)[2:14]:
            print(f"  {line}")
        return 1
    TARGET.write_text(text, encoding="utf-8", newline="\n")
    print(f"已按 uv.lock 重写 {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
