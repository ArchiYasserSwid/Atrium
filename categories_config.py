"""
categories_config.py
Centralized, portable taxonomy & weighted classifier for:
  - 23 Block Categories (BLOCK_CATEGORIES)
  - 10 Material Categories inside 13_Materials (MATERIAL_CATEGORIES)
Pure Python standard library only (safe to import from 3ds Max Python, _tg_venv, and _ai_venv).
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Dict, List, Optional, Sequence, Tuple

BLOCK_CATEGORIES: List[str] = [
    "01A_Sofas_Sectionals",
    "01B_Armchairs_Poufs",
    "01C_Chairs_Stools",
    "02A_Dining_Tables",
    "02B_Coffee_Center_Tables",
    "02C_Side_Console_Desks",
    "03A_Beds_Headboards",
    "03B_Wardrobes_Closets",
    "03C_TV_Units_Cabinets",
    "04A_Chandeliers_Pendants",
    "04B_Wall_Ceiling_Spots",
    "04C_Floor_Table_Lamps",
    "05A_Rugs_Curtains_Textiles",
    "05B_Art_Mirrors_Frames",
    "05C_Decor_Vases_Books",
    "06A_Kitchen_Appliances",
    "06B_Bathroom_Sanitary",
    "07A_Indoor_Plants_Pots",
    "07B_Trees_Outdoor_Landscape",
    "08A_Doors_Windows_Stairs",
    "08B_Wall_Panels_Fireplaces",
    "09_People_Vehicles",
    "10_Full_Scenes",
]

MATERIAL_CATEGORIES: List[str] = [
    "01_Wood",
    "02_Marble_Stone",
    "03_Paint_Plaster",
    "04_Fabric_Leather",
    "05_Metal",
    "06_Concrete_Terrazzo",
    "07_Tiles_Ceramic",
    "08_Glass_Water",
    "09_Ground_Nature",
    "10_Other_Materials",
]

OLD_BLOCK_CATEGORY_FALLBACKS: Dict[str, Tuple[List[str], str]] = {
    "01_Seating": (
        ["01A_Sofas_Sectionals", "01B_Armchairs_Poufs", "01C_Chairs_Stools"],
        "01A_Sofas_Sectionals",
    ),
    "02_Tables": (
        ["02A_Dining_Tables", "02B_Coffee_Center_Tables", "02C_Side_Console_Desks"],
        "02B_Coffee_Center_Tables",
    ),
    "03_Beds_Storage": (
        ["03A_Beds_Headboards", "03B_Wardrobes_Closets", "03C_TV_Units_Cabinets"],
        "03C_TV_Units_Cabinets",
    ),
    "04_Lighting": (
        ["04A_Chandeliers_Pendants", "04B_Wall_Ceiling_Spots", "04C_Floor_Table_Lamps"],
        "04A_Chandeliers_Pendants",
    ),
    "05_Decor_Art": (
        ["05A_Rugs_Curtains_Textiles", "05B_Art_Mirrors_Frames", "05C_Decor_Vases_Books"],
        "05C_Decor_Vases_Books",
    ),
    "06_Kitchen_Bath": (
        ["06A_Kitchen_Appliances", "06B_Bathroom_Sanitary"],
        "06A_Kitchen_Appliances",
    ),
    "07_Plants_Landscape": (
        ["07A_Indoor_Plants_Pots", "07B_Trees_Outdoor_Landscape"],
        "07A_Indoor_Plants_Pots",
    ),
    "08_Architecture_Materials": (
        ["08A_Doors_Windows_Stairs", "08B_Wall_Panels_Fireplaces"],
        "08B_Wall_Panels_Fireplaces",
    ),
}


def _norm_text(raw: str) -> str:
    txt = re.sub(r"[_\-\.\+/]+", " ", raw or "")
    txt = re.sub(r"\s+", " ", txt)
    return txt.strip().lower()


# Each rule: (category_id, [(compiled_pattern, base_weight), ...])
def _compile_rules(spec: List[Tuple[str, List[Tuple[str, float]]]]) -> List[Tuple[str, List[Tuple[re.Pattern, float]]]]:
    out: List[Tuple[str, List[Tuple[re.Pattern, float]]]] = []
    for cat, pats in spec:
        compiled = [(re.compile(pat, re.IGNORECASE | re.UNICODE), w) for pat, w in pats]
        out.append((cat, compiled))
    return out


_BLOCK_RULES = _compile_rules([
    ("01A_Sofas_Sectionals", [
        (r"\b(?:sofas?|sectionals?|couches?|couch|loveseats?|modular\s+sofas?|chesterfields?|divans?|daybeds?)\b", 1.5),
        (r"(?:كنب|صوفا)", 1.5),
    ]),
    ("01B_Armchairs_Poufs", [
        (r"\b(?:armchairs?|lounge\s+chairs?|accent\s+chairs?|club\s+chairs?|wingbacks?|recliners?|poufs?|ottomans?|footstools?|beanbags?)\b", 1.6),
        (r"(?:كرسي\s*مفرد|بوف)", 1.6),
    ]),
    ("01C_Chairs_Stools", [
        (r"\b(?:dining\s+chairs?|bar\s+stools?|counter\s+stools?|barstools?|office\s+chairs?|desk\s+chairs?|stools?|benches|bench)\b", 1.5),
        (r"\b(?<!arm)(?<!lounge\s)(?<!accent\s)(?<!club\s)chairs?\b", 1.1),
        (r"(?:كراسي|كرسي|بار)", 1.1),
    ]),
    ("02A_Dining_Tables", [
        (r"\b(?:dining\s+tables?|dining\s+sets?|dinning|dinner\s+tables?)\b", 1.6),
        (r"\bdining\b(?!\s+chair)", 1.0),
        (r"(?:طاولة\s*طعام|سفرة)", 1.6),
    ]),
    ("02B_Coffee_Center_Tables", [
        (r"\b(?:coffee\s+tables?|center\s+tables?|centre\s+tables?|low\s+tables?|cocktail\s+tables?|tea\s+tables?|nesting\s+tables?)\b", 1.6),
        (r"\btables?\b(?!\s+lamp)(?!\s+ware)", 0.4),
        (r"(?:طاولة\s*وسط|طاولة\s*قهوة)", 1.6),
    ]),
    ("02C_Side_Console_Desks", [
        (r"\b(?:side\s+tables?|end\s+tables?|consoles?|desks?|office\s+tables?|study\s+tables?|bedsides?|nightstands?|dressing\s+tables?|makeup\s+tables?|vanity\s+tables?)\b", 1.6),
        (r"(?:كونسول|مكتب|كومودينو)", 1.6),
    ]),
    ("03A_Beds_Headboards", [
        (r"\b(?:beds?|headboards?|mattresses|mattress|bunk\s+beds?|cribs?|bedroom\s+beds?)\b(?!\s*(?:lamp|table|side))", 1.5),
        (r"(?:سرير|سراير|تخت)", 1.5),
    ]),
    ("03B_Wardrobes_Closets", [
        (r"\b(?:wardrobes?|closets?|dressing\s+rooms?|walk\s+in\s+closets?|armoires?|clothing\s+racks?)\b", 1.6),
        (r"(?:خزانة\s*ملابس|دريسنج|دولاب)", 1.6),
    ]),
    ("03C_TV_Units_Cabinets", [
        (r"\b(?:tv\s+units?|tv\s+stands?|tv\s+walls?|media\s+consoles?|sideboards?|credenzas?|buffets?|cabinets?|chest\s+of\s+drawers?|dressers?|commodes?|bookcases?|bookshelves?|shelving|shelves|shelf|display\s+cabinets?|vitrines?)\b", 1.6),
        (r"(?:وحدة\s*تلفزيون|بوفيه|مكتبة|رفوف)", 1.6),
    ]),
    ("04A_Chandeliers_Pendants", [
        (r"\b(?:chandeliers?|pendants?|pendant\s+lights?|suspensions?|hanging\s+lamps?|linear\s+pendants?|ceiling\s+pendants?)\b", 1.6),
        (r"\blighting\b", 0.4),
        (r"(?:ثريا|نجف|معلق)", 1.6),
    ]),
    ("04B_Wall_Ceiling_Spots", [
        (r"\b(?:wall\s+lamps?|sconces?|appliques?|wall\s+lights?|ceiling\s+lights?|flush\s+mounts?|spotlights?|spot\s+lights?|track\s+lights?|downlights?|recessed\s+lights?|linear\s+lights?|led\s+strips?)\b", 1.7),
        (r"(?:أبليك|ابليك|سبوت|جداري)", 1.7),
    ]),
    ("04C_Floor_Table_Lamps", [
        (r"\b(?:floor\s+lamps?|standing\s+lamps?|table\s+lamps?|desk\s+lamps?|bedside\s+lamps?|torchieres?)\b", 1.8),
        (r"(?:أباجورة|مصباح)", 1.6),
    ]),
    ("05A_Rugs_Curtains_Textiles", [
        (r"\b(?:rugs?|carpets?|kilims?|runner\s+rugs?|curtains?|drapes?|tulle|blinds|roller\s+shades?|pillows?|cushions?|throw\s+blankets?|plaids?|bedding|towels?)\b", 1.6),
        (r"(?:سجاد|ستارة|ستائر|وسادة)", 1.6),
    ]),
    ("05B_Art_Mirrors_Frames", [
        (r"\b(?:paintings?|artworks?|wall\s+art|canvases|canvas|frames?|posters?|pictures?|sculpture\s+walls?|bas\s+reliefs?|mirrors?|wall\s+mirrors?|floor\s+mirrors?)\b", 1.6),
        (r"(?:لوحة|لوحات|مرآة|مرايا)", 1.6),
    ]),
    ("05C_Decor_Vases_Books", [
        (r"\b(?:vases?|bowls?|trays?|candles?|books?|magazines?|figurines?|statues?|sculptures?|clocks?|baskets?|boxes|decor\s+sets?|accessories|accessory|ornaments?|ceramic\s+sets?|ceramics|tableware)\b", 1.5),
        (r"\bdecor\b", 0.4),
        (r"(?:فازة|ديكور|تحفة)", 1.5),
    ]),
    ("06A_Kitchen_Appliances", [
        (r"\b(?:kitchens?|islands?|ovens?|fridges?|refrigerators?|stoves?|cooktops?|range\s+hoods?|microwaves?|dishwashers?|coffee\s+machines?|espressos?|kettles?|toasters?|kitchen\s+sinks?|kitchen\s+faucets?|appliances?)\b", 1.6),
        (r"(?:مطبخ)", 1.6),
    ]),
    ("06B_Bathroom_Sanitary", [
        (r"\b(?:baths?|bathrooms?|bathtubs?|freestanding\s+tubs?|showers?|toilets?|wcs?|bidets?|basins?|washbasins?|bathroom\s+vanit(?:y|ies)|bathroom\s+sinks?|bathroom\s+faucets?|sinks?|faucets?|mixers?|towel\s+warmers?|towel\s+racks?|soap\s+dispensers?)\b", 1.6),
        (r"(?:حمام|مغسلة|بانيو|شاور)", 1.6),
    ]),
    ("07A_Indoor_Plants_Pots", [
        (r"\b(?:indoor\s+plants?|houseplants?|potted\s+plants?|planters?|pots?|ficus|monstera|olive\s+tree\s+pots?|palm\s+pots?|flower\s+vases?|bouquets?|dried\s+flowers?|flowers?|pampas|succulents?|organics)\b", 1.7),
        (r"\bplants?\b", 0.45),
        (r"(?:نبات\s*داخلي|أصيص|نباتات)", 1.6),
    ]),
    ("07B_Trees_Outdoor_Landscape", [
        (r"\b(?:trees?|outdoor\s+plants?|bushes|bush|shrubs?|hedges?|grass\s+patch|gardens?|landscapes?|pergolas?|gazebos?|pools?|swimming\s+pools?|sunbeds?|sun\s+loungers?|outdoor\s+furniture|patios?|barbecues?|fountains?|rocks?|stone\s+boulders?|outdoor)\b", 1.5),
        (r"(?:شجرة|اشجار|شجر|حديقة|حدائق|خارجي)", 1.5),
    ]),
    ("08A_Doors_Windows_Stairs", [
        (r"\b(?:doors?|entrance\s+doors?|sliding\s+doors?|windows?|curtain\s+walls?|stairs?|staircases?|railings?|balustrades?|handrails?|gates?|fences?)\b", 1.6),
        (r"(?:باب|ابواب|نافذة|شبابيك|درج)", 1.6),
    ]),
    ("08B_Wall_Panels_Fireplaces", [
        (r"\b(?:wall\s+panels?|boiserie|moldings?|mouldings?|cornices?|skirtings?|slat\s+walls?|wood\s+slats?|acoustic\s+panels?|ceiling\s+panels?|panels?|fireplaces?|hearths?|columns?|pillars?|arch(?:es)?|radiators?|switches|sockets?|air\s+conditioners?|gypsum|architect(?:ure)?)\b", 1.5),
        (r"(?:تجليد|بانوهات|مدفأة|حوائط)", 1.5),
    ]),
    ("09_People_Vehicles", [
        (r"\b(?:persons?|people|humans?|men|man|women|woman|child(?:ren)?|cars?|vehicles?|suvs?|bikes?|bicycles?|motorcycles?|boats?|yachts?|ships?)\b", 1.6),
        (r"(?:شخص|اشخاص|سيارة|سيارات)", 1.6),
    ]),
    ("10_Full_Scenes", [
        (r"\b(?:full\s+scenes?|interior\s+scenes?|exterior\s+scenes?|living\s+room\s+scenes?|bedroom\s+scenes?|villas?|buildings?|facades?|cafes?|restaurants?|office\s+scenes?|shops?|clinics?)\b", 1.8),
        (r"(?:مشهد\s*كامل)", 1.8),
    ]),
])


_MATERIAL_RULES = _compile_rules([
    ("01_Wood", [
        (r"\b(?:wood|oak|walnut|parquet|herringbone|chevron|veneer|laminate|timber|planks?|decking)\b", 1.5),
        (r"(?:خشب|باركيه)", 1.5),
    ]),
    ("02_Marble_Stone", [
        (r"\b(?:marble|travertine|granite|onyx|stone|slate|limestone|sandstone|quartzite)\b", 1.5),
        (r"(?:رخام|حجر|ترافرتين)", 1.5),
    ]),
    ("03_Paint_Plaster", [
        (r"\b(?:paint|plaster|stucco|limewash|microcement|venetian\s+plaster|wallpapers?|wall\s+paint|matte\s+wall|gypsum)\b", 1.5),
        (r"(?:دهان|جص|ستوكو)", 1.5),
    ]),
    ("04_Fabric_Leather", [
        (r"\b(?:fabric|cloth|textile|boucle|linen|velvet|wool|cotton|silk|leather|suede|rug\s+textures?|carpet\s+textures?|embroidery)\b", 1.5),
        (r"(?:قماش|جلد)", 1.5),
    ]),
    ("05_Metal", [
        (r"\b(?:metal|brass|bronze|chrome|gold|steel|stainless|iron|copper|aluminum|aluminium|brushed\s+metal|anodized|corten|patina)\b", 1.5),
        (r"(?:معدن|نحاس)", 1.5),
    ]),
    ("06_Concrete_Terrazzo", [
        (r"\b(?:concrete|cncrete|cement|terrazzo|brutalist|raw\s+concrete)\b", 1.6),
        (r"(?:خرسانة|بيتون|تيرازو)", 1.6),
    ]),
    ("07_Tiles_Ceramic", [
        (r"\b(?:tile|tiles|ceramic|ceramics|porcelain|mosaic|brick|subway\s+tile|zellige|terracotta)\b", 1.6),
        (r"(?:بلاط|سيراميك|قرميد)", 1.6),
    ]),
    ("08_Glass_Water", [
        (r"\b(?:glass|mirror|frosted|fluted\s+glass|reeded\s+glass|ribbed\s+glass|water|pool\s+water)\b", 1.6),
        (r"(?:زجاج)", 1.6),
    ]),
    ("09_Ground_Nature", [
        (r"\b(?:grass|soil|dirt|mud|sand|gravel|pebbles?|asphalt|road|bark|moss|foliage|pavement)\b", 1.6),
        (r"(?:عشب|تربة)", 1.6),
    ]),
])


_LEGACY_TAG_ARTIFACT_RE = re.compile(
    r"\b0[1-8]\s+(?:seating|tables|beds\s+storage|lighting|decor\s+art|kitchen\s+bath|plants\s+landscape|architecture\s+materials)\b",
    re.IGNORECASE,
)


def _distinct_hits(pat: re.Pattern, text: str) -> int:
    if not text:
        return 0
    hits = {m.group(0).strip().lower() for m in pat.finditer(text)}
    return min(3, len(hits))


def _score_rules(
    rules: List[Tuple[str, List[Tuple[re.Pattern, float]]]],
    name: str,
    caption: str,
    tags: Sequence[str],
    allowed_set: Optional[set] = None,
) -> Dict[str, float]:
    name_norm = _norm_text(name)
    cap_norm = _norm_text(caption or "")
    tags_raw = _norm_text(" ".join(str(t) for t in (tags or [])))
    tags_norm = _norm_text(_LEGACY_TAG_ARTIFACT_RE.sub(" ", tags_raw))
    scores: Dict[str, float] = defaultdict(float)

    for cat, pats in rules:
        if allowed_set is not None and cat not in allowed_set:
            continue
        for pat, weight in pats:
            nh = _distinct_hits(pat, name_norm)
            if nh:
                scores[cat] += weight * 2.5 * nh
            ch = _distinct_hits(pat, cap_norm)
            if ch:
                scores[cat] += weight * 1.6 * ch
            th = _distinct_hits(pat, tags_norm)
            if th:
                scores[cat] += weight * 0.6 * th
    return scores


def classify_block_category(
    name: str,
    caption: str = "",
    tags: Sequence[str] = (),
    allowed_categories: Optional[Sequence[str]] = None,
    default_category: str = "_99_Needs_Visual_Check",
) -> str:
    """Classify a 3D block into one of the 23 BLOCK_CATEGORIES (or fallback/default)."""
    allowed_set = set(allowed_categories) if allowed_categories else None
    scores = _score_rules(_BLOCK_RULES, name, caption, tags, allowed_set=allowed_set)
    if not scores:
        return default_category
    order_ref = list(allowed_categories) if allowed_categories else BLOCK_CATEGORIES
    return max(
        scores.keys(),
        key=lambda c: (round(scores[c], 4), -(order_ref.index(c) if c in order_ref else 999)),
    )


def classify_material_category(
    name: str,
    caption: str = "",
    tags: Sequence[str] = (),
    default_category: str = "10_Other_Materials",
) -> str:
    """Classify a material/texture pack into one of the 10 MATERIAL_CATEGORIES."""
    scores = _score_rules(_MATERIAL_RULES, name, caption, tags, allowed_set=None)
    if not scores:
        return default_category
    return max(
        scores.keys(),
        key=lambda c: (round(scores[c], 4), -(MATERIAL_CATEGORIES.index(c) if c in MATERIAL_CATEGORIES else 999)),
    )
