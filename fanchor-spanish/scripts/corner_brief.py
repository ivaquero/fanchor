"""简报渲染：把 intake 收集到的参数排成一页 Markdown，交给 skill 主体读取。

这一层只做**排版**：取值与校验留在 `corner_config.py`（`resolve_answers()` 已经
把 answers 解析成可读标签），面向人的文案全部来自配置的 `style.i18n` —— 本模块
不硬编码任何语言。

为什么单独成模块
    简报的排版规则（哪一行先、什么时候写「由场地派生」、实地稿的 structure 行怎么
    带站点摘要）与「配置怎么解析、intake 怎么推进」是两件事。以前它们住在同一个
    2000 行文件里，改简报要滚过整个状态机。
"""

from __future__ import annotations

__all__ = ["render_brief"]


def render_brief(cfg, answers: dict) -> str:
    """把 intake 收集的参数整理为清晰的 Markdown 简报。

    返回 Markdown 字符串（不调用任何 LLM / openai）。所有展示文本均取自
    `style.i18n`，本模块不硬编码任何语言文案。

    简报由 skill 主体读取后，据此产出完整主持脚本，把「参数收集」与
    「内容生成」彻底解耦。
    """
    i18n = cfg.style.get("i18n", {}) or {}
    t = i18n.get

    r = cfg.resolve_answers(answers)
    L: list[str] = []
    L.extend((t("brief_title", "# Corner 主持简报（brief）"), ""))
    intro = t("brief_intro")
    if intro:
        L.extend((intro, ""))
    L.append(t("constraints_header", "## 基础约束"))
    form = t("constraint_form")
    if form:
        L.append(form)
    lang = t("constraint_output_lang")
    if lang:
        L.append(lang)
    exam_levels = "、".join(r["exam_levels"]) or "—"
    L.extend(
        (
            f"- {t('exam_label', '评分体系标签')}：{exam_levels}",
            "",
            t("collected_header", "## 已收集参数"),
        )
    )
    L.append(t("scenario_line", "- **场景**：{v}").format(v=r["scenario_label"]))
    rec = r["recommend_labels"]
    if rec:
        L.append(
            t("recommend_line", "- **推荐语法点（{site}）**：{v}").format(
                site=r["scenario_label"], v="、".join(rec)
            )
        )
    if r["city_label"]:
        L.append(t("city_line", "- **城市**：{v}").format(v=r["city_label"]))
    if r["venue_label"]:
        L.append(t("venue_line", "- **场馆**：{v}").format(v=r["venue_label"]))
        L.append(
            t("venue_bank_line", "- **题库**：{v}").format(
                v=f"assets/questions/{r['venue_bank']}.json"
            )
        )
    L.append(t("level_line", "- **水平**：{v}").format(v=r["level_label"]))
    gp1 = ", ".join(r["grammar_primary_labels"]) or "—"
    L.append(t("grammar1_line", "- **一级语法点**：{v}").format(v=gp1))
    gp2 = ", ".join(r["grammar_secondary_labels"]) or "—"
    L.append(t("grammar2_line", "- **二级语法点**：{v}").format(v=gp2))
    sujets = ", ".join(r["topics"]) or "—"
    if r["topics_derived"]:
        sujets += t("topic_derived_note", "")
    L.extend(
        (
            t("topics_line", "- **话题**：{v}").format(v=sujets),
            t("scale_line", "- **规模**：{v}").format(v=r["scale_label"]),
        )
    )
    L.append(
        t("vocab_line", "- **词汇量目标**：{lo}–{hi} 词").format(
            lo=r["vocab"][0], hi=r["vocab"][1]
        )
    )
    L.extend(
        (
            t("phases_line", "- **阶段**：{v}").format(
                v=", ".join(r["phases"]) or "—"
            ),
            t("pos_line", "- **词性分组**：{v}").format(
                v=", ".join(r["pos_groups"]) or "—"
            ),
            "",
            t("output_req_header", "## 产出要求（交给 skill 主体）"),
        )
    )
    ori = t("output_req_intro")
    if ori:
        L.append(ori)
    structure = t("structure_line_field" if r["is_field"] else "structure_line")
    if structure:
        if r["is_field"]:
            structure = structure.format(v=r["field_summary"])
        L.append(f"- {structure}")
    vocab_note = t("vocab_note_line")
    if vocab_note:
        L.append(f"- {vocab_note}")
    if r["is_field"]:
        field_note = t("field_note_line")
        if field_note:
            L.append(f"- {field_note}")
    rules = r.get("exam_rules", "")
    if rules:
        # 前缀以全角「：」结尾，其后不再补空格（避免渲染出「： 」）
        L.append(f"{t('exam_rules_prefix', '- **评分标注规则**：')}{rules}")
    L.extend(
        t("rubric_line", "- **{level}**：{abilities}（{feature}）").format(
            level=rb.get("level", ""),
            abilities=rb.get("abilities", ""),
            feature=rb.get("feature", ""),
        )
        for rb in r.get("exam_rubric", [])
    )
    no_hr = t("no_hr_rule")
    if no_hr:
        L.append(no_hr)
    return "\n".join(L) + "\n"
