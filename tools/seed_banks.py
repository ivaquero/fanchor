#!/usr/bin/env python3
"""一次性工具：给 en / es 补三份入池话题的种子题库。

英语原先只有 travel 一份、西语只有 viaje / aprendizaje_ingles 两份，
话题池却是 14 个主题。样例模式按 topic_id 选题库时，多数话题只能回落到
旅行题 —— 用户选「美食」拿到「旅行」，很困惑。这里补三个高频主题，
每份 12 题（与馆站题库同量级），用 `build_skeleton` 出骨架，
题文与提示词由本文件给定，避免手抄 meta 的四处计数副本。

用完后可删除；保留是为了可复算。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# (lang, slug, topic_id, 三段标题, 题文/提示词列表)
SEEDS = [
    (
        "en",
        "food",
        "food",
        ("Food at home", "Eating out", "Food and society"),
        [
            (
                "What is the dish you cook most often? Walk us through it.",
                ["cook", "recipe", "ingredients", "everyday"],
            ),
            (
                "What did you eat for breakfast today?",
                ["breakfast", "coffee", "toast", "usual"],
            ),
            (
                "Who taught you to cook, and what did you learn?",
                ["learn", "family", "teach", "childhood"],
            ),
            (
                "What is a traditional dish from your region?",
                ["traditional", "region", "local", "recipe"],
            ),
            (
                "Describe the best meal you have ever had.",
                ["best meal", "memorable", "restaurant", "taste"],
            ),
            (
                "What is the strangest food you have ever tried?",
                ["strange", "try", "flavour", "unusual"],
            ),
            (
                "Do you prefer eating at home or in a restaurant? Why?",
                ["at home", "restaurant", "prefer", "reasons"],
            ),
            (
                "How do you choose a restaurant when travelling?",
                ["review", "recommendation", "price", "local"],
            ),
            (
                "What makes a restaurant worth coming back to?",
                ["service", "atmosphere", "food quality", "return"],
            ),
            (
                "Has your diet changed in the last few years? How?",
                ["diet", "changed", "healthy", "habits"],
            ),
            (
                "Should people eat less meat? Give your reasons.",
                ["less meat", "environment", "health", "argument"],
            ),
            (
                "Why is food important in a culture?",
                ["culture", "identity", "celebration", "tradition"],
            ),
        ],
    ),
    (
        "en",
        "cinema",
        "cinema",
        ("Films you know", "Going to the cinema", "Cinema and culture"),
        [
            (
                "What was the last film you watched?",
                ["title", "last night", "genre", "watch"],
            ),
            (
                "Who is your favourite actor or director?",
                ["favourite", "actor", "director", "why"],
            ),
            (
                "What kind of films do you enjoy most?",
                ["genre", "comedy", "drama", "prefer"],
            ),
            (
                "Describe a film that stayed with you.",
                ["memorable", "ending", "story", "emotion"],
            ),
            (
                "Do you prefer films or series? Why?",
                ["films", "series", "prefer", "length"],
            ),
            (
                "When did you last go to a cinema?",
                ["cinema", "ticket", "screen", "company"],
            ),
            (
                "What makes a good film for you?",
                ["plot", "acting", "music", "direction"],
            ),
            (
                "Have you ever walked out of a film? Why?",
                ["walk out", "boring", "disappointing", "reason"],
            ),
            (
                "How do you choose what to watch?",
                ["review", "recommendation", "rating", "trailer"],
            ),
            (
                "Should films be dubbed or subtitled?",
                ["dubbed", "subtitles", "language", "opinion"],
            ),
            (
                "Do cinemas still matter in the age of streaming?",
                ["streaming", "cinema", "future", "experience"],
            ),
            (
                "Why do some films become classics?",
                ["classic", "time", "story", "influence"],
            ),
        ],
    ),
    (
        "en",
        "music",
        "music",
        ("Music in your life", "Listening and playing", "Music and society"),
        [
            (
                "What music do you listen to most often?",
                ["genre", "everyday", "playlist", "often"],
            ),
            (
                "Which song do you know by heart?",
                ["song", "lyrics", "sing along", "memory"],
            ),
            (
                "When do you usually listen to music?",
                ["commute", "work", "relax", "morning"],
            ),
            (
                "Who is your favourite musician or band?",
                ["favourite", "band", "artist", "why"],
            ),
            (
                "Do you play any instrument?",
                ["instrument", "learn", "practice", "guitar"],
            ),
            (
                "Describe a concert or live show you remember.",
                ["concert", "live", "crowd", "atmosphere"],
            ),
            (
                "Has a song ever helped you through a difficult time?",
                ["comfort", "difficult", "song", "mood"],
            ),
            (
                "Do you prefer live music or recordings?",
                ["live", "recording", "prefer", "sound"],
            ),
            (
                "What music was popular when you were young?",
                ["young", "popular", "nostalgia", "change"],
            ),
            (
                "How do you discover new music?",
                ["recommendation", "radio", "streaming", "friends"],
            ),
            (
                "Should musicians be paid more for streaming?",
                ["streaming", "pay", "artists", "opinion"],
            ),
            (
                "Why does music matter in a community?",
                ["community", "shared", "identity", "celebration"],
            ),
        ],
    ),
    (
        "es",
        "gastronomia",
        "gastronomia",
        ("La comida de cada día", "Comer fuera", "La comida y la sociedad"),
        [
            (
                "¿Cuál es el plato que más sueles cocinar?",
                ["cocinar", "receta", "ingredientes", "diario"],
            ),
            ("¿Qué desayunaste hoy?", ["desayuno", "café", "pan", "habitual"]),
            (
                "¿Quién te enseñó a cocinar?",
                ["aprender", "familia", "enseñar", "infancia"],
            ),
            (
                "¿Cuál es un plato típico de tu región?",
                ["típico", "región", "local", "receta"],
            ),
            (
                "Describe la mejor comida que has probado.",
                ["mejor comida", "restaurante", "sabor", "recuerdo"],
            ),
            (
                "¿Qué comida rara has probado alguna vez?",
                ["raro", "probar", "sabor", "inesperado"],
            ),
            (
                "¿Prefieres comer en casa o en un restaurante?",
                ["en casa", "restaurante", "preferir", "razones"],
            ),
            (
                "¿Cómo eliges un restaurante al viajar?",
                ["reseña", "recomendación", "precio", "local"],
            ),
            (
                "¿Qué hace que un restaurante merezca volver?",
                ["servicio", "ambiente", "calidad", "volver"],
            ),
            (
                "¿Ha cambiado tu dieta en los últimos años?",
                ["dieta", "cambiar", "salud", "hábitos"],
            ),
            (
                "¿Deberíamos comer menos carne?",
                ["menos carne", "medio ambiente", "salud", "argumentos"],
            ),
            (
                "¿Por qué es importante la comida en una cultura?",
                ["cultura", "identidad", "fiesta", "tradición"],
            ),
        ],
    ),
    (
        "es",
        "cine",
        "cine",
        ("Las películas que conoces", "Ir al cine", "El cine y la cultura"),
        [
            (
                "¿Cuál fue la última película que viste?",
                ["título", "últimamente", "género", "ver"],
            ),
            (
                "¿Quién es tu actor o director favorito?",
                ["favorito", "actor", "director", "por qué"],
            ),
            (
                "¿Qué género de películas te gusta más?",
                ["género", "comedia", "drama", "preferir"],
            ),
            (
                "Describe una película que te quedó grabada.",
                ["memorable", "final", "historia", "emoción"],
            ),
            (
                "¿Prefieres películas o series?",
                ["películas", "series", "preferir", "duración"],
            ),
            (
                "¿Cuándo fuiste por última vez al cine?",
                ["cine", "entrada", "pantalla", "compañía"],
            ),
            (
                "¿Qué hace buena una película para ti?",
                ["guion", "actuación", "música", "dirección"],
            ),
            (
                "¿Has salido de una película a mitad? ¿Por qué?",
                ["salir", "aburrida", "decepcionante", "motivo"],
            ),
            (
                "¿Cómo eliges qué ver?",
                ["reseña", "recomendación", "calificación", "tráiler"],
            ),
            (
                "¿Deberían doblarse o subtitularse las películas?",
                ["doblar", "subtítulos", "idioma", "opinión"],
            ),
            (
                "¿Tiene sentido el cine en la era del streaming?",
                ["streaming", "cine", "futuro", "experiencia"],
            ),
            (
                "¿Por qué algunas películas se vuelven clásicos?",
                ["clásico", "tiempo", "historia", "influencia"],
            ),
        ],
    ),
    (
        "es",
        "musica",
        "musica",
        ("La música en tu vida", "Escuchar y tocar", "La música y la sociedad"),
        [
            (
                "¿Qué música escuchas más a menudo?",
                ["género", "diario", "lista", "a menudo"],
            ),
            (
                "¿Qué canción te sabes de memoria?",
                ["canción", "letra", "cantar", "recuerdo"],
            ),
            (
                "¿Cuándo sueles escuchar música?",
                ["trayecto", "trabajar", "relajarse", "mañana"],
            ),
            (
                "¿Quién es tu músico o grupo favorito?",
                ["favorito", "grupo", "artista", "por qué"],
            ),
            (
                "¿Tocas algún instrumento?",
                ["instrumento", "aprender", "practicar", "guitarra"],
            ),
            (
                "Describe un concierto que recuerdes.",
                ["concierto", "directo", "público", "ambiente"],
            ),
            (
                "¿Te ha ayudado una canción en un momento difícil?",
                ["consuelo", "difícil", "canción", "ánimo"],
            ),
            (
                "¿Prefieres música en directo o grabada?",
                ["directo", "grabación", "preferir", "sonido"],
            ),
            (
                "¿Qué música estaba de moda cuando eras joven?",
                ["joven", "moda", "nostalgia", "cambio"],
            ),
            (
                "¿Cómo descubres música nueva?",
                ["recomendación", "radio", "streaming", "amigos"],
            ),
            (
                "¿Debería pagarse más a los músicos por el streaming?",
                ["streaming", "pago", "artistas", "opinión"],
            ),
            (
                "¿Por qué importa la música en una comunidad?",
                ["comunidad", "compartir", "identidad", "fiesta"],
            ),
        ],
    ),
]


def main() -> int:
    from engine.corner_bank import build_skeleton
    from engine.corner_config import load_config
    from engine.profile import load_profile, use

    for lang, slug, topic, (p1, p2, p3), items in SEEDS:
        profile = load_profile(ROOT / "data" / lang / "profile.json")
        with use(profile):
            cfg = load_config()
            bank = build_skeleton(slug, cfg, kind="corner_script", topic=topic)
            bank["meta"]["hint_label"] = (
                "Keywords" if lang == "en" else "Palabras clave"
            )
            # 阶段 id 由各语言配置决定（en=discussion / es=discusion），不照抄英文。
            phase_id = bank["phases"][0]["id"]
            bank["questions"] = [
                {
                    "id": i + 1,
                    "src_no": None,
                    "phase": phase_id,
                    "part": 1 if i < 4 else (2 if i < 8 else 3),
                    "text": text,
                    "cefr": [
                        "B1",
                        "B1",
                        "B1",
                        "B1",
                        "B2",
                        "B2",
                        "B2",
                        "B2",
                        "C1",
                        "C1",
                        "C1",
                        "C1",
                    ][i],
                    "hints": hints,
                }
                for i, (text, hints) in enumerate(items)
            ]
            for idx, label in zip((1, 2, 3), (p1, p2, p3)):
                part = next(p for p in bank["parts"] if p["index"] == idx)
                part["label"] = label
                part["heading"] = (
                    f"Part {idx} — {label}"
                    if lang == "en"
                    else f"Parte {idx} — {label}"
                )
                part["question_ids"] = [
                    q["id"] for q in bank["questions"] if q["part"] == idx
                ]
            bank["meta"]["question_count"] = len(bank["questions"])
            for phase in bank["phases"]:
                phase["question_count"] = sum(
                    1 for q in bank["questions"] if q["phase"] == phase["id"]
                )
        path = ROOT / "data" / lang / "assets" / "questions" / f"{slug}.json"
        path.write_bytes(
            (json.dumps(bank, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        )
        print(f"已生成 {path.relative_to(ROOT)}：{len(items)} 题")
    return 0


if __name__ == "__main__":
    sys.exit(main())
