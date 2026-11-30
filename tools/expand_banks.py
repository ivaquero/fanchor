#!/usr/bin/env python3
"""一次性工具：把 6 份新种子题库从 12 题扩到 31 题。

渲染回环（tests/test_render.py::test_every_bank_round_trips）要求圆桌脚本
必须有 1 道破冰题 + 30 道讨论题（3 部分各 10 道），12 题的馆站题库走的是
另一条路径。这里给每个主题补足 19 道问句与关键词，与前 12 道一起去重。

用完后可删除；保留是为了可复算。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# slug -> (破冰题, [(题文, 提示词) × 30])；按 B1→C1 递进，3 部分各 10 道。
BANKS = {
    "en/food": (
        (
            "What food reminds you of home?",
            ["home", "comfort food", "memory", "family"],
        ),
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
                "Is there a food you refused to eat as a child?",
                ["refuse", "childhood", "vegetables", "change"],
            ),
            (
                "What is your idea of a perfect dinner with friends?",
                ["friends", "dinner", "sharing", "atmosphere"],
            ),
            (
                "Have you ever cooked for a large group?",
                ["cook", "group", "organise", "stress"],
            ),
            (
                "Which kitchen tool could you not live without?",
                ["tool", "knife", "pan", "essential"],
            ),
            (
                "How important is presentation when you cook?",
                ["presentation", "plating", "appearance", "taste"],
            ),
            (
                "What food could you eat every day?",
                ["every day", "staple", "rice", "bread"],
            ),
            (
                "Are there dishes you associate with a season?",
                ["season", "summer", "winter", "holiday"],
            ),
            (
                "How has cooking changed since you were young?",
                ["changed", "convenience", "traditional", "time"],
            ),
            (
                "What is a food trend you do not understand?",
                ["trend", "fashion", "unusual", "opinion"],
            ),
            (
                "Would you try insects as food? Why or why not?",
                ["insects", "protein", "reluctant", "culture"],
            ),
            (
                "Should schools teach children to cook?",
                ["schools", "skills", "healthy", "argument"],
            ),
            (
                "How does food advertising affect what we eat?",
                ["advertising", "choose", "sugar", "influence"],
            ),
            (
                "Is it possible to eat well on a small budget?",
                ["budget", "cheap", "nutritious", "planning"],
            ),
            (
                "Why do people eat differently when they travel?",
                ["travel", "curiosity", "local", "habits"],
            ),
            (
                "What can a shared meal teach us about a culture?",
                ["shared", "culture", "ritual", "values"],
            ),
            (
                "Should people eat less meat? Give your reasons.",
                ["less meat", "environment", "health", "argument"],
            ),
            (
                "How can we reduce food waste at home?",
                ["waste", "leftovers", "planning", "freeze"],
            ),
            (
                "Do you trust food labels and health claims?",
                ["labels", "claims", "trust", "information"],
            ),
            (
                "Why is food important in a culture?",
                ["culture", "identity", "celebration", "tradition"],
            ),
            (
                "Will people still cook in twenty years?",
                ["future", "convenience", "automation", "opinion"],
            ),
            (
                "What is the single most important thing about a meal for you?",
                ["important", "company", "taste", "moment"],
            ),
        ],
    ),
    "en/cinema": (
        (
            "Which film could you watch again and again?",
            ["rewatch", "favourite", "comfort", "why"],
        ),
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
                "Do you read reviews before watching a film?",
                ["reviews", "spoilers", "critics", "opinion"],
            ),
            (
                "Which film changed the way you think?",
                ["changed", "message", "perspective", "impact"],
            ),
            (
                "Is there a film you were too young to understand?",
                ["too young", "childhood", "revisit", "meaning"],
            ),
            (
                "What role does music play in a film?",
                ["soundtrack", "mood", "tension", "memory"],
            ),
            (
                "Do you notice the cinematography in a film?",
                ["camera", "shots", "visual", "style"],
            ),
            (
                "Which adaptation of a book did you prefer?",
                ["adaptation", "book", "compare", "changes"],
            ),
            (
                "How do you feel about long films?",
                ["length", "three hours", "patience", "story"],
            ),
            (
                "Have you ever been frightened by a film?",
                ["scary", "horror", "reaction", "night"],
            ),
            (
                "What is a film everyone should see?",
                ["essential", "classic", "recommend", "why"],
            ),
            (
                "Silent films or modern blockbusters?",
                ["silent", "blockbuster", "effects", "prefer"],
            ),
            (
                "Should films be dubbed or subtitled?",
                ["dubbed", "subtitles", "language", "opinion"],
            ),
            (
                "Do film awards reflect quality?",
                ["awards", "oscars", "quality", "opinion"],
            ),
            (
                "How do film festivals help small productions?",
                ["festivals", "independent", "audience", "support"],
            ),
            (
                "Is it right to remake old films?",
                ["remake", "original", "nostalgia", "opinion"],
            ),
            ("What makes a film age well?", ["age well", "timeless", "story", "style"]),
            (
                "Do cinemas still matter in the age of streaming?",
                ["streaming", "cinema", "future", "experience"],
            ),
            (
                "How has streaming changed what we watch?",
                ["streaming", "choice", "habits", "algorithm"],
            ),
            (
                "Should cinemas show more local films?",
                ["local", "independent", "programme", "community"],
            ),
            (
                "Why do some films become classics?",
                ["classic", "time", "story", "influence"],
            ),
            (
                "What will cinema look like in twenty years?",
                ["future", "technology", "prediction", "opinion"],
            ),
            (
                "Which film best describes your generation?",
                ["generation", "identity", "represent", "why"],
            ),
        ],
    ),
    "en/music": (
        ("What song always makes you smile?", ["song", "smile", "mood", "memory"]),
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
                "Is there a song you associate with a place?",
                ["place", "memory", "travel", "song"],
            ),
            (
                "Do you sing in the shower or the car?",
                ["sing", "shower", "car", "private"],
            ),
            (
                "Which instrument sounds best to you?",
                ["instrument", "piano", "violin", "sound"],
            ),
            (
                "How do lyrics affect your enjoyment of a song?",
                ["lyrics", "meaning", "language", "story"],
            ),
            (
                "What music do your friends listen to?",
                ["friends", "taste", "share", "different"],
            ),
            (
                "Have you learnt a song in another language?",
                ["language", "learn", "pronunciation", "meaning"],
            ),
            (
                "Do you like singing in a group?",
                ["group", "choir", "together", "karaoke"],
            ),
            (
                "What is the loudest concert you have attended?",
                ["loud", "concert", "volume", "ears"],
            ),
            (
                "Would you pay a lot to see a favourite artist?",
                ["ticket price", "favourite", "worth", "budget"],
            ),
            (
                "How has technology changed how we listen?",
                ["streaming", "headphones", "devices", "change"],
            ),
            (
                "Should musicians be paid more for streaming?",
                ["streaming", "pay", "artists", "opinion"],
            ),
            (
                "Does music help you concentrate?",
                ["concentrate", "study", "work", "background"],
            ),
            (
                "Can music express things words cannot?",
                ["express", "emotion", "words", "argument"],
            ),
            (
                "Why does music matter in a community?",
                ["community", "shared", "identity", "celebration"],
            ),
            (
                "Should children learn music at school?",
                ["school", "education", "creative", "benefits"],
            ),
            (
                "Is there a national music you are proud of?",
                ["national", "pride", "tradition", "identity"],
            ),
            (
                "How does music change as people age?",
                ["age", "taste", "change", "memory"],
            ),
            (
                "Do you trust music recommendation algorithms?",
                ["algorithm", "discover", "repeat", "opinion"],
            ),
            (
                "What would the world be like without music?",
                ["without", "imagine", "impact", "loss"],
            ),
            (
                "Which song describes your life this year?",
                ["this year", "describe", "choose", "why"],
            ),
        ],
    ),
    "es/gastronomia": (
        (
            "¿Qué comida te recuerda a tu infancia?",
            ["infancia", "recuerdo", "familia", "sabor"],
        ),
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
                "¿Hay algún plato que te disgustaba de niño?",
                ["disgustar", "niño", "verduras", "cambiar"],
            ),
            (
                "¿Cómo sería tu cena perfecta con amigos?",
                ["amigos", "cena", "compartir", "ambiente"],
            ),
            (
                "¿Alguna vez has cocinado para mucha gente?",
                ["cocinar", "grupo", "organizar", "estrés"],
            ),
            (
                "¿Qué utensilio de cocina no puedes vivir sin él?",
                ["utensilio", "cuchillo", "sartén", "esencial"],
            ),
            (
                "¿Es importante la presentación de la comida?",
                ["presentación", "emplatar", "apariencia", "sabor"],
            ),
            (
                "¿Qué comida podrías comer todos los días?",
                ["cada día", "básico", "arroz", "pan"],
            ),
            (
                "¿Hay platos que asocias con una estación?",
                ["estación", "verano", "invierno", "fiesta"],
            ),
            (
                "¿Cómo ha cambiado la cocina desde que eras joven?",
                ["cambiar", "comodidad", "tradicional", "tiempo"],
            ),
            (
                "¿Qué moda gastronómica no entiendes?",
                ["moda", "tendencia", "extraño", "opinión"],
            ),
            (
                "¿Probarías insectos como alimento?",
                ["insectos", "proteína", "rechazo", "cultura"],
            ),
            (
                "¿Debería enseñarse a cocinar en las escuelas?",
                ["escuelas", "habilidades", "salud", "argumentos"],
            ),
            (
                "¿Cómo afecta la publicidad a lo que comemos?",
                ["publicidad", "elegir", "azúcar", "influencia"],
            ),
            (
                "¿Se puede comer bien con poco presupuesto?",
                ["presupuesto", "barato", "nutrición", "planificar"],
            ),
            (
                "¿Por qué comemos distinto al viajar?",
                ["viajar", "curiosidad", "local", "hábitos"],
            ),
            (
                "¿Qué enseña una comida compartida sobre una cultura?",
                ["compartir", "cultura", "ritual", "valores"],
            ),
            (
                "¿Deberíamos comer menos carne?",
                ["menos carne", "medio ambiente", "salud", "argumentos"],
            ),
            (
                "¿Cómo reducir el desperdicio de comida en casa?",
                ["desperdicio", "sobras", "planificar", "congelar"],
            ),
            (
                "¿Confías en las etiquetas de los alimentos?",
                ["etiquetas", "información", "confianza", "salud"],
            ),
            (
                "¿Por qué es importante la comida en una cultura?",
                ["cultura", "identidad", "fiesta", "tradición"],
            ),
            (
                "¿Se seguirá cocinando dentro de veinte años?",
                ["futuro", "comodidad", "tecnología", "opinión"],
            ),
            (
                "¿Qué es lo más importante de una comida para ti?",
                ["importante", "compañía", "sabor", "momento"],
            ),
        ],
    ),
    "es/cine": (
        (
            "¿Qué película podrías ver una y otra vez?",
            ["repetir", "favorita", "cómoda", "por qué"],
        ),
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
                "¿Lees críticas antes de ver una película?",
                ["críticas", "spoilers", "opinión", "elegir"],
            ),
            (
                "¿Qué película cambió tu forma de pensar?",
                ["cambiar", "mensaje", "perspectiva", "impacto"],
            ),
            (
                "¿Hay una película que no entendiste de joven?",
                ["joven", "infancia", "revisar", "significado"],
            ),
            (
                "¿Qué papel cumple la música en una película?",
                ["banda sonora", "ambiente", "tensión", "memoria"],
            ),
            (
                "¿Te fijas en la fotografía de una película?",
                ["cámara", "planos", "visual", "estilo"],
            ),
            (
                "¿Qué adaptación de un libro te gustó más?",
                ["adaptación", "libro", "comparar", "cambios"],
            ),
            (
                "¿Te gustan las películas largas?",
                ["duración", "tres horas", "paciencia", "historia"],
            ),
            (
                "¿Has tenido miedo con una película?",
                ["miedo", "terror", "reacción", "noche"],
            ),
            (
                "¿Qué película debería ver todo el mundo?",
                ["imprescindible", "clásico", "recomendar", "por qué"],
            ),
            (
                "¿Cine mudo o grandes producciones?",
                ["mudo", "blockbuster", "efectos", "preferir"],
            ),
            (
                "¿Deberían doblarse o subtitularse las películas?",
                ["doblar", "subtítulos", "idioma", "opinión"],
            ),
            (
                "¿Reflejan los premios la calidad?",
                ["premios", "oscars", "calidad", "opinión"],
            ),
            (
                "¿Cómo ayudan los festivales al cine pequeño?",
                ["festivales", "independiente", "público", "apoyo"],
            ),
            (
                "¿Está bien rehacer películas antiguas?",
                ["rehacer", "original", "nostalgia", "opinión"],
            ),
            (
                "¿Qué hace que una película envejezca bien?",
                ["envejecer", "atemporal", "historia", "estilo"],
            ),
            (
                "¿Tiene sentido el cine en la era del streaming?",
                ["streaming", "cine", "futuro", "experiencia"],
            ),
            (
                "¿Cómo ha cambiado el streaming lo que vemos?",
                ["streaming", "elección", "hábitos", "algoritmo"],
            ),
            (
                "¿Deberían los cines mostrar más cine local?",
                ["local", "independiente", "programación", "comunidad"],
            ),
            (
                "¿Por qué algunas películas se vuelven clásicos?",
                ["clásico", "tiempo", "historia", "influencia"],
            ),
            (
                "¿Cómo será el cine dentro de veinte años?",
                ["futuro", "tecnología", "predicción", "opinión"],
            ),
            (
                "¿Qué película describe mejor a tu generación?",
                ["generación", "identidad", "representar", "por qué"],
            ),
        ],
    ),
    "es/musica": (
        (
            "¿Qué canción te alegra siempre el día?",
            ["canción", "alegría", "ánimo", "recuerdo"],
        ),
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
                "¿Hay una canción que asocies con un lugar?",
                ["lugar", "recuerdo", "viaje", "canción"],
            ),
            (
                "¿Cantas en la ducha o en el coche?",
                ["cantar", "ducha", "coche", "intimidad"],
            ),
            (
                "¿Qué instrumento te suena mejor?",
                ["instrumento", "piano", "violín", "sonido"],
            ),
            (
                "¿Cómo afectan las letras a tu gusto por una canción?",
                ["letras", "significado", "idioma", "historia"],
            ),
            (
                "¿Qué música escuchan tus amigos?",
                ["amigos", "gusto", "compartir", "diferente"],
            ),
            (
                "¿Has aprendido una canción en otro idioma?",
                ["idioma", "aprender", "pronunciación", "significado"],
            ),
            ("¿Te gusta cantar en grupo?", ["grupo", "coro", "juntos", "karaoke"]),
            (
                "¿Cuál ha sido el concierto más ruidoso que has ido?",
                ["ruidoso", "concierto", "volumen", "oídos"],
            ),
            (
                "¿Pagarías mucho por ver a tu artista favorito?",
                ["entrada", "favorito", "vale la pena", "presupuesto"],
            ),
            (
                "¿Cómo ha cambiado la tecnología la forma de escuchar?",
                ["streaming", "auriculares", "dispositivos", "cambio"],
            ),
            (
                "¿Debería pagarse más a los músicos por el streaming?",
                ["streaming", "pago", "artistas", "opinión"],
            ),
            (
                "¿Te ayuda la música a concentrarte?",
                ["concentrarse", "estudiar", "trabajar", "fondo"],
            ),
            (
                "¿Puede la música expresar lo que las palabras no?",
                ["expresar", "emoción", "palabras", "argumento"],
            ),
            (
                "¿Por qué importa la música en una comunidad?",
                ["comunidad", "compartir", "identidad", "fiesta"],
            ),
            (
                "¿Deberían los niños aprender música en la escuela?",
                ["escuela", "educación", "creatividad", "beneficios"],
            ),
            (
                "¿Hay una música nacional que te enorgullezca?",
                ["nacional", "orgullo", "tradición", "identidad"],
            ),
            (
                "¿Cómo cambia el gusto musical con la edad?",
                ["edad", "gusto", "cambiar", "recuerdo"],
            ),
            (
                "¿Confías en los algoritmos de recomendación?",
                ["algoritmo", "descubrir", "repetir", "opinión"],
            ),
            (
                "¿Cómo sería el mundo sin música?",
                ["sin música", "imaginar", "impacto", "pérdida"],
            ),
            (
                "¿Qué canción describe tu año?",
                ["este año", "describir", "elegir", "por qué"],
            ),
        ],
    ),
}


def main() -> int:
    for key, (ice, items) in BANKS.items():
        lang, slug = key.split("/")
        path = ROOT / "data" / lang / "assets" / "questions" / f"{slug}.json"
        raw = path.read_bytes()
        bank = json.loads(raw)
        ice_id, hints = ice
        assert len(items) == 30, (key, len(items))
        qs = [
            {
                "id": 1,
                "src_no": None,
                "phase": bank["phases"][0]["id"],
                "part": None,
                "text": ice_id,
                "cefr": "B1",
                "hints": hints,
            }
        ]
        for i, (text, hints) in enumerate(items):
            cefr = ["B1"] * 8 + ["B2"] * 14 + ["C1"] * 6 + ["C2"] * 2
            qs.append(
                {
                    "id": i + 2,
                    "src_no": None,
                    "phase": bank["phases"][-1]["id"],
                    "part": i // 10 + 1,
                    "text": text,
                    "cefr": cefr[i],
                    "hints": hints,
                }
            )
        bank["questions"] = qs
        bank["meta"]["question_count"] = len(qs)
        for phase in bank["phases"]:
            phase["question_count"] = sum(1 for q in qs if q["phase"] == phase["id"])
        for part in bank["parts"]:
            part["question_ids"] = [q["id"] for q in qs if q["part"] == part["index"]]
        nl = "\r\n" if b"\r\n" in raw else "\n"
        path.write_bytes(
            (json.dumps(bank, ensure_ascii=False, indent=2) + nl).encode("utf-8")
        )
        print(f"已扩充 {key}：{len(qs)} 题")
    return 0


if __name__ == "__main__":
    sys.exit(main())
