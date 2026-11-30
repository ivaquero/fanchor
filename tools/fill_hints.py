#!/usr/bin/env python3
"""一次性工具：给三份历史题库回填提示词关键词。

这些题库的源文档未入仓，题目还在但 `hints` 是空的 —— 渲染出的稿子因此没有
关键词提示，和模型生成稿的形态对不上。这里按题号给出目标语言关键词，
由 `corner_bank.add_hints` 复用同一套计数同步逻辑写回，不手改四处计数副本。

用完后本文件可以删除；保留它只是为了可复算与审计。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

HINTS = {
    "es/viaje": {
        1: ["primera vez", "al llegar", "la ciudad", "recuerdos"],
        2: ["el año pasado", "con quién", "destino", "compañía"],
        3: ["visitar", "lugar favorito", "por qué", "impresión"],
        4: ["anécdota", "divertida", "inesperada", "sucedió"],
        5: ["probar", "plato típico", "sabor", "comida local"],
        6: ["algo salió mal", "problema", "solución", "improvisar"],
        7: ["sorprender", "expectativas", "diferente", "por qué"],
        8: ["el más divertido", "comparar", "recuerdos", "razones"],
        9: ["conocer gente", "amistad", "huella", "recuerdo"],
        10: ["comparar", "mejor", "diferencias", "por qué"],
        11: ["el más importante", "vida", "significado", "por qué"],
        12: ["de niño", "de joven", "recordar", "qué pasó"],
        13: ["cambiar", "manera de ver", "aprender", "consecuencias"],
        14: ["dificultad", "imprevisto", "aprender", "lección"],
        15: ["emocionar", "conmover", "momento", "sentimiento"],
        16: ["conocer", "persona importante", "vida", "destino"],
        17: ["impresión fuerte", "volver", "lugar", "motivo"],
        18: ["repetir", "volver", "haría distinto", "arrepentimiento"],
        19: ["revivir", "un solo día", "elegir", "por qué"],
        20: ["comprender", "uno mismo", "el mundo", "descubrimiento"],
        21: ["turismo", "cambiar", "ciudad", "últimos años"],
        22: ["turismo de masas", "consecuencias", "positivas", "negativas"],
        23: ["antes", "ahora", "diferencias", "tecnología"],
        24: ["redes sociales", "ponerse de moda", "opinión", "turismo"],
        25: ["proteger", "destruir", "postura", "argumentos"],
        26: ["viajar menos", "planeta", "medio ambiente", "argumentos"],
        27: ["pandemia", "restricciones", "enseñanza", "cambio"],
        28: ["identidad cultural", "viajes", "herencia", "influencia"],
        29: ["viajeros", "exploradores", "mundo actual", "papel"],
        30: ["valor de viajar", "sociedad", "hoy", "opinión"],
    },
    "fr/projets-5ans": {
        1: ["premier projet", "prochains mois", "commencer", "envie"],
        2: ["pays rêvé", "destination", "visiter", "souhait"],
        3: ["attirer", "destination", "culture", "raisons"],
        4: ["destination", "cinq ans", "grand voyage", "projeter"],
        5: ["avec qui", "partir", "compagnon", "voyage"],
        6: ["spécial", "activité", "découvrir", "voyage"],
        7: ["lire", "type de livre", "préférence", "genres"],
        8: ["combien de livres", "par an", "habitude", "lecture"],
        9: ["livre", "absolument", "d'ici cinq ans", "envie"],
        10: ["auteur", "sujet", "découvrir", "curiosité"],
        11: ["où", "quand", "prendre le temps", "rituel"],
        12: ["métier", "plaire", "aujourd'hui", "satisfaction"],
        13: ["domaine", "avenir", "intérêt", "orienter"],
        14: ["métier", "dans cinq ans", "objectif", "vocation"],
        15: ["études", "formation", "réussir", "efforts"],
        16: ["où", "travailler", "ville", "avenir"],
        17: ["santé", "aujourd'hui", "forme", "habitudes"],
        18: ["sport", "en ce moment", "activité", "régularité"],
        19: ["plan de santé", "cinq ans", "objectifs", "bouger"],
        20: ["manger", "bouger", "différent", "habitudes"],
        21: ["avec qui", "sport", "promenades", "compagnie"],
        22: ["dépenses", "argent", "aujourd'hui", "budget"],
        23: ["budget", "économies", "épargner", "gérer"],
        24: ["plus grande dépense", "cinq ans", "projet", "priorité"],
        25: ["grand projet", "importance", "pourquoi", "motivation"],
        26: ["financer", "dépense", "économies", "solutions"],
        27: ["où", "habiter", "maintenant", "logement"],
        28: ["satisfait", "logement actuel", "points", "améliorer"],
        29: ["où", "habiter", "dans cinq ans", "projet"],
        30: ["seul", "en famille", "amis", "logement futur"],
    },
    "fr/voyage": {
        1: ["où", "dernier voyage", "destination", "partir"],
        2: ["avec qui", "compagnon", "famille", "amis"],
        3: ["qu'est-ce que", "sur place", "activités", "visiter"],
        4: ["plat", "préféré", "cuisine", "goût"],
        5: ["réserver", "billet", "en ligne", "agence"],
        6: ["anecdote", "marrante", "voyage", "souvenir"],
        7: ["destination", "inoubliable", "pourquoi", "impression"],
        8: ["culture", "différente", "découvrir", "surprise"],
        9: ["problème", "pendant le voyage", "réagir", "solution"],
        10: ["changer", "regard sur le monde", "voyage", "comprendre"],
        11: ["souvenir", "choisir", "garder", "lequel"],
        12: ["plus d'argent", "où irais-tu", "destinations", "rêve"],
        13: ["avec qui", "voudrais partir", "compagnon", "idéal"],
        14: ["voyager gratuitement", "que ferais-tu", "opportunité", "choix"],
        15: ["une semaine libre", "quand", "partir", "destination"],
        16: ["autre ville", "vivre", "choisir", "pourquoi"],
        17: ["conseiller", "un ami", "ton pays", "incontournable"],
        18: ["climat", "changer", "habitudes", "voyage"],
        19: ["moyen de transport", "long voyage", "train", "avion"],
        20: ["remonter le temps", "referais", "voyage", "regret"],
        21: ["tout le monde", "voyager", "meilleur", "uniforme"],
        22: ["seul", "accompagné", "préférence", "pourquoi"],
        23: ["langue étrangère", "aidé", "voyage", "communication"],
        24: ["réduire", "impact écologique", "voyages", "solutions"],
        25: ["voyage luxe", "aventure modeste", "préférence", "budget"],
        26: ["perdu", "sans téléphone", "ville étrangère", "réaction"],
        27: ["combien de pays", "visités", "recommander", "favori"],
        28: ["voyager seul", "mieux", "d'accord", "arguments"],
        29: ["touristes", "respecter", "culture locale", "opinion"],
        30: ["tourisme de masse", "détruire", "sites", "solutions"],
        31: ["voyage", "transforme", "gens", "toujours vrai"],
    },
}


def main() -> int:
    for key, by_id in HINTS.items():
        lang, stem = key.split("/")
        path = ROOT / "data" / lang / "assets" / "questions" / f"{stem}.json"
        raw = path.read_bytes()
        bank = json.loads(raw)
        for q in bank["questions"]:
            words = by_id.get(q["id"])
            if not words:
                continue
            if q.get("hints"):
                print(f"跳过 {key}#{q['id']}：已有提示词")
                continue
            q["hints"] = words
        # 只改提示词数组，题数 / 阶段计数 / parts 都不变，无需联动。
        # 保留原行尾（这两份是 LF），不经过文本模式转换。
        nl = "\r\n" if b"\r\n" in raw else "\n"
        out = json.dumps(bank, ensure_ascii=False, indent=2) + nl
        path.write_bytes(out.encode("utf-8"))
        print(f"已回填 {key}：{len(by_id)} 题")
    return 0


if __name__ == "__main__":
    sys.exit(main())
