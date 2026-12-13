"""本技能包的身份常量：同族语言包之间唯一允许的差异（仅标准库）。

七个 `corner_*` 引擎（`corner_config` / `corner_skill` / `corner_bank` /
`corner_brief` / `corner_memory` / `corner_pdf` / `corner_audit`，连同 `profile.py`）
逐字节相同，单一真源在仓库根的 `engine/`；本文件是那条规则的
例外 —— 每个语言包各持一份，取值不同。引擎只从这里读身份，所以「加一门语言」
= 复制整包 + 改本文件，不用碰任何引擎代码。

改完引擎跑 `python tools/sync_core.py` 同步到各语言包，`--check` 只比不改。
"""

from __future__ import annotations

__all__ = [
    "DEFAULT_CONFIG_NAME",
    "EXAM_TAGS",
    "INDEX_HEADING",
    "LANG",
    "PDF_DEFAULT_LANG",
    "PDF_KICKER",
    "PDF_KICKER_FALLBACK",
    "SKILL_NAME",
]

# 包名必须等于目录名与 SKILL.md frontmatter 的 name，否则宿主不会加载。
SKILL_NAME = "fanchor-english"
# 语言键，仅用于日志、错误信息与 PDF 断词。
LANG = "en"
# 本包资产的唯一配置文件名；审计会拦下引用了其它语言配置的文件。
DEFAULT_CONFIG_NAME = "en-corner-config.json"

# PDF 页眉小字，按语言键取。本包只保留自己这一支：别的外语角由各自的包持有
# 同名脚本，互不交叉；留着别人的页眉只会让「本包只服务英语」变成一句空话。
PDF_KICKER = {"en": "ENGLISH CONVERSATION CIRCLE"}
# 文件名推断不出语言时的回落语言，以及表里查不到时的页眉兜底文案。
PDF_DEFAULT_LANG = "en"
PDF_KICKER_FALLBACK = "ENGLISH CONVERSATION CIRCLE"

# 等级标签里的考试家族：`1. 题干 (CEFR B1)` 只认本语言的考试名。英语角不绑
# IELTS / TOEFL —— 那是一套独立的分数体系，与 CEFR 档位不是一一对应；直接用
# CEFR 既准确又能和法/西两包的 B1–C2 梯度对齐。
EXAM_TAGS = "CEFR"
# 「问题总览」小节的标题正则（不含忽略大小写）；其后是纯题文索引，不参与比对。
INDEX_HEADING = r"^##+\s+.*(?:Overview|Index).*questions?\s*$"
