#!/usr/bin/env python3
"""一次性工具：给 en / fr / es 补「超市购物」场地的种子题库。

新增 `supermarket` 场地后，该场地在样例模式下没有题库可反推（`sample.py` 会回落到
别的题库），用户选「超市购物」拿到的是不相干的题。这里按 `field_visit` 的站点结构
生成三份 `field_script` 题库：每个包 5 站 × 3 题，题文与提示词由本文件给定，
meta / phases / parts 三处计数副本一律由 `build_skeleton` 与本节逻辑推出。

用完后可删除；保留是为了可复算。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# (lang, slug, topic_id, hint_label, 五站站名, [(题文, 提示词), ...] 共 15 条，按站顺序)
SEEDS = [
    (
        "en",
        "supermarket",
        "food",
        "Keywords",
        [
            "Entrance and trolleys",
            "Fruit and vegetables",
            "The chilled aisle",
            "Dry goods",
            "Checkout",
        ],
        [
            (
                "You have just walked in: what do you notice first, and what does it make you want to buy?",
                ["entrance", "first sight", "offer", "smell"],
            ),
            (
                "Why are the trolleys so much bigger than the baskets?",
                ["trolley", "basket", "size", "design"],
            ),
            (
                "Does a big trolley make you buy more? What would you change?",
                ["buy more", "self-control", "list", "change"],
            ),
            (
                "How do you tell whether this fruit is ripe without touching it?",
                ["ripe", "colour", "smell", "label"],
            ),
            (
                "Which of these costs about the same as a coffee, and which costs about the same as a meal?",
                ["price", "per kilo", "compare", "about"],
            ),
            (
                "Should a supermarket sell fruit that is out of season?",
                ["out of season", "import", "environment", "choice"],
            ),
            (
                "Find the price per litre for two milks: which one is actually cheaper?",
                ["per litre", "unit price", "own brand", "cheaper"],
            ),
            (
                "Why is the milk at the back of the shop instead of near the door?",
                ["at the back", "layout", "walk past", "design"],
            ),
            (
                "If the shop had no own-brand products, what would change for you?",
                ["own brand", "would change", "loyalty", "price"],
            ),
            (
                "Which shelf is at your eye level, and what has been put there?",
                ["eye level", "shelf", "reach", "brand"],
            ),
            (
                "Compare these two bags of rice: what do you look at first?",
                ["weight", "origin", "price", "packaging"],
            ),
            (
                "Should the cheapest product be placed at eye level? Why or why not?",
                ["cheapest", "fair", "profit", "argument"],
            ),
            (
                "What is displayed next to the till, and why is it there?",
                ["till", "impulse", "queue", "small item"],
            ),
            (
                "Self-checkout or a cashier: which do you choose, and what does it cost you?",
                ["self-checkout", "cashier", "time", "prefer"],
            ),
            (
                "Do you ever leave with more than you planned? What made you do it?",
                ["planned", "impulse buy", "list", "regret"],
            ),
        ],
    ),
    (
        "fr",
        "supermarket",
        "gastronomie",
        "Mots-clés",
        [
            "L'entrée et les chariots",
            "Fruits et légumes",
            "Le rayon frais",
            "Les rayons secs",
            "Les caisses",
        ],
        [
            (
                "Vous venez d'entrer : qu'est-ce que vous remarquez en premier, et qu'est-ce que cela vous donne envie d'acheter ?",
                ["l'entrée", "première impression", "l'odeur", "l'offre"],
            ),
            (
                "Pourquoi les chariots sont-ils tellement plus grands que les paniers ?",
                ["le chariot", "le panier", "la taille", "le choix"],
            ),
            (
                "Avec un grand chariot, achète-t-on davantage ? Que changeriez-vous ?",
                ["acheter plus", "la liste", "se retenir", "changer"],
            ),
            (
                "Comment savoir si ce fruit est mûr sans le toucher ?",
                ["mûr", "la couleur", "l'odeur", "l'étiquette"],
            ),
            (
                "Lequel de ces produits coûte à peu près le prix d'un café, et lequel le prix d'un repas ?",
                ["le prix", "le kilo", "comparer", "environ"],
            ),
            (
                "Un supermarché devrait-il vendre des fruits hors saison ?",
                ["hors saison", "importer", "l'environnement", "le choix"],
            ),
            (
                "Cherchez le prix au litre de deux laits : lequel est vraiment le moins cher ?",
                ["le litre", "le prix au kilo", "la marque", "le moins cher"],
            ),
            (
                "Pourquoi le lait est-il au fond du magasin et non près de l'entrée ?",
                ["au fond", "le parcours", "passer devant", "la stratégie"],
            ),
            (
                "S'il n'y avait plus de marques distributeur, qu'est-ce qui changerait pour vous ?",
                ["la marque distributeur", "changerait", "la fidélité", "le prix"],
            ),
            (
                "Quel rayon est à hauteur des yeux, et qu'y a-t-on mis ?",
                ["hauteur des yeux", "le rayon", "à portée", "la marque"],
            ),
            (
                "Comparez ces deux paquets de riz : que regardez-vous en premier ?",
                ["le poids", "l'origine", "le prix", "l'emballage"],
            ),
            (
                "Faut-il placer le produit le moins cher à hauteur des yeux ? Pourquoi ?",
                ["le moins cher", "juste", "la marge", "l'argument"],
            ),
            (
                "Qu'y a-t-il à côté de la caisse, et pourquoi est-ce là ?",
                ["la caisse", "l'achat impulsif", "la file", "le petit format"],
            ),
            (
                "Caisse automatique ou caissier : que choisissez-vous, et qu'est-ce que cela vous coûte ?",
                ["la caisse automatique", "le caissier", "le temps", "préférer"],
            ),
            (
                "Est-ce qu'il vous arrive de sortir avec plus que prévu ? Qu'est-ce qui vous a fait craquer ?",
                ["prévu", "l'achat impulsif", "la liste", "le regret"],
            ),
        ],
    ),
    (
        "es",
        "supermarket",
        "gastronomia",
        "Palabras clave",
        [
            "La entrada y los carros",
            "Frutas y verduras",
            "La sección de refrigerados",
            "Los estantes secos",
            "Las cajas",
        ],
        [
            (
                "Acaban de entrar: ¿qué ven primero y qué les dan ganas de comprar?",
                ["la entrada", "lo primero", "el olor", "la oferta"],
            ),
            (
                "¿Por qué los carros son mucho más grandes que las cestas?",
                ["el carro", "la cesta", "el tamaño", "el diseño"],
            ),
            (
                "Con un carro grande, ¿se compra más? ¿Qué cambiarían?",
                ["comprar más", "la lista", "controlarse", "cambiar"],
            ),
            (
                "¿Cómo saben si esta fruta está madura sin tocarla?",
                ["madura", "el color", "el olor", "la etiqueta"],
            ),
            (
                "¿Cuál de estos cuesta más o menos lo mismo que un café y cuál lo mismo que una comida?",
                ["el precio", "el kilo", "comparar", "más o menos"],
            ),
            (
                "¿Debería un supermercado vender fruta fuera de temporada?",
                ["fuera de temporada", "importar", "el medio ambiente", "la elección"],
            ),
            (
                "Busquen el precio por litro de dos leches: ¿cuál es realmente más barata?",
                ["el litro", "el precio unitario", "la marca blanca", "más barata"],
            ),
            (
                "¿Por qué la leche está al fondo de la tienda y no cerca de la entrada?",
                ["al fondo", "el recorrido", "pasar por delante", "la estrategia"],
            ),
            (
                "Si no existieran las marcas blancas, ¿qué cambiaría para ustedes?",
                ["la marca blanca", "cambiaría", "la fidelidad", "el precio"],
            ),
            (
                "¿Qué estante está a la altura de los ojos y qué han puesto allí?",
                ["a la altura de los ojos", "el estante", "a mano", "la marca"],
            ),
            (
                "Comparen estas dos bolsas de arroz: ¿qué miran primero?",
                ["el peso", "el origen", "el precio", "el envase"],
            ),
            (
                "¿Debería ponerse el producto más barato a la altura de los ojos? ¿Por qué?",
                ["el más barato", "justo", "el margen", "el argumento"],
            ),
            (
                "¿Qué hay al lado de la caja y por qué está ahí?",
                ["la caja", "la compra impulsiva", "la cola", "el formato pequeño"],
            ),
            (
                "¿Caja automática o cajero: qué eligen y qué les cuesta?",
                ["la caja automática", "el cajero", "el tiempo", "preferir"],
            ),
            (
                "¿Les pasa salir con más de lo que pensaban? ¿Qué los hizo caer?",
                [
                    "lo previsto",
                    "la compra impulsiva",
                    "la lista",
                    "el arrepentimiento",
                ],
            ),
        ],
    ),
]

# 15 条题按难度递进：每站第 1 题 B1、第 2 题 B2、第 3 题 C1。
CEFR_BY_SLOT = ("B1", "B2", "C1")
PER_STATION = 3


def main() -> int:
    from engine.corner_bank import build_skeleton
    from engine.corner_config import load_config
    from engine.profile import load_profile, use

    for lang, slug, topic, hint_label, station_labels, items in SEEDS:
        profile = load_profile(ROOT / "data" / lang / "profile.json")
        with use(profile):
            cfg = load_config()
            bank = build_skeleton(slug, cfg, kind="field_script", topic=topic)
            bank["meta"]["hint_label"] = hint_label
            bank["meta"]["title"] = {
                "en": "Supermarket in five stops",
                "fr": "Le supermarché en cinq stations",
                "es": "El supermercado en cinco paradas",
            }[lang]
            bank["meta"]["source_title"] = (
                f"{profile.skill_name} — {bank['meta']['title']}"
            )
            phase_id = bank["phases"][0]["id"]
            bank["questions"] = [
                {
                    "id": i + 1,
                    "src_no": None,
                    "phase": phase_id,
                    "part": i // PER_STATION + 1,
                    "text": text,
                    "cefr": CEFR_BY_SLOT[i % PER_STATION],
                    "hints": hints,
                }
                for i, (text, hints) in enumerate(items)
            ]
            for idx, label in enumerate(station_labels, 1):
                part = next(p for p in bank["parts"] if p["index"] == idx)
                part["label"] = label
                part["heading"] = f"### Station {idx} — {label}"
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
        print(f"已生成 {path.relative_to(ROOT)}：{len(items)} 题 / 5 站")
    return 0


if __name__ == "__main__":
    sys.exit(main())
