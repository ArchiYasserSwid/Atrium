r"""
ai_search_worker.py
Offline CLIP Visual & Semantic Search Worker for 3ds Max Block Library.
Runs inside isolated <library_root>\_max_plugin\_ai_venv and communicates via JSON Lines
over stdout (and stdin in --daemon mode) with library_browser.py via QProcess.
"""

from __future__ import annotations

import argparse
import colorsys
import json
import os
import re
import shutil
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

PLUGIN_DIR = Path(__file__).resolve().parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from categories_config import BLOCK_CATEGORIES, MATERIAL_CATEGORIES  # noqa: E402

DEFAULT_LIBRARY_ROOT = PLUGIN_DIR.parent
CLOUD_INDEX_PATH = PLUGIN_DIR / "telegram_cloud_index.json"
ASSETS_INDEX_PATH = PLUGIN_DIR / "assets_index.json"
DEFAULT_EMBEDDINGS_PATH = PLUGIN_DIR / "clip_embeddings.npz"
COLOR_PALETTE_CACHE_PATH = PLUGIN_DIR / "color_palette_cache.json"
MODEL_CACHE_DIR = PLUGIN_DIR / "_ai_models"

CLIP_MODEL_NAME = "ViT-B-32"
CLIP_PRETRAINED = "laion2b_s34b_b79k"
MODEL_TAG = f"{CLIP_MODEL_NAME}:{CLIP_PRETRAINED}"

ARCHITECTURAL_PALETTE: List[Tuple[str, str]] = [
    ("White/Ivory", "#F3EFE6"),
    ("Warm Beige/Cream", "#DCCCB4"),
    ("Natural Oak/Tan", "#C29563"),
    ("Walnut/Dark Wood", "#6B452A"),
    ("Warm Grey/Taupe", "#968E84"),
    ("Charcoal/Black", "#2E3035"),
    ("Olive/Sage Green", "#6E8264"),
    ("Terracotta/Rust", "#B85D3B"),
    ("Brass/Gold", "#C9A246"),
    ("Muted Blue/Teal", "#4E7D8C"),
    ("Pastel/Other", "#C99DA9"),
]

BLOCK_CATEGORY_PROMPTS: Dict[str, str] = {
    "01A_Sofas_Sectionals": "a 3d furniture render of a sofa, sectional couch, loveseat, or modular sofa",
    "01B_Armchairs_Poufs": "a 3d furniture render of a single armchair, lounge chair, recliner, pouf, or ottoman",
    "01C_Chairs_Stools": "a 3d furniture render of a dining chair, office chair, bar stool, stool, or bench",
    "02A_Dining_Tables": "a 3d furniture render of a dining table or dining table set with chairs",
    "02B_Coffee_Center_Tables": "a 3d furniture render of a low coffee table, center table, or nesting tea table",
    "02C_Side_Console_Desks": "a 3d furniture render of a side table, console table, office desk, nightstand, or vanity table",
    "03A_Beds_Headboards": "a 3d furniture render of a bedroom bed with upholstered headboard and bedding",
    "03B_Wardrobes_Closets": "a 3d interior render of a wardrobe closet, glass clothing cabinet, or walk-in closet",
    "03C_TV_Units_Cabinets": "a 3d furniture render of a tv unit console, sideboard credenza, bookcase, shelving, or cabinet",
    "04A_Chandeliers_Pendants": "a 3d lighting render of a hanging chandelier, pendant light, or suspension lamp",
    "04B_Wall_Ceiling_Spots": "a 3d lighting render of a wall sconce lamp, ceiling light, spotlight, or linear led light",
    "04C_Floor_Table_Lamps": "a 3d lighting render of a standing floor lamp or bedside table lamp",
    "05A_Rugs_Curtains_Textiles": "a 3d interior render of an area rug, carpet, window curtain drapes, throw pillow, or blanket",
    "05B_Art_Mirrors_Frames": "a 3d decor render of framed wall art painting, canvas artwork, bas-relief, or decorative mirror",
    "05C_Decor_Vases_Books": "a 3d decor render of decorative vases, ceramic bowls, trays, candles, books, or sculpture objects",
    "06A_Kitchen_Appliances": "a 3d render of kitchen cabinetry, kitchen island, oven, refrigerator, coffee machine, or kitchen sink",
    "06B_Bathroom_Sanitary": "a 3d render of a bathroom bathtub, shower enclosure, toilet, washbasin vanity, or bathroom faucet",
    "07A_Indoor_Plants_Pots": "a 3d render of an indoor potted plant, houseplant in ceramic planter, ficus, or flower bouquet",
    "07B_Trees_Outdoor_Landscape": "a 3d render of an outdoor tree, garden shrub, pergola, swimming pool lounger, or patio furniture",
    "08A_Doors_Windows_Stairs": "a 3d architectural render of an interior door, window frame, staircase, or railing",
    "08B_Wall_Panels_Fireplaces": "a 3d architectural render of decorative wall paneling boiserie, wood slats, fireplace, or column",
    "09_People_Vehicles": "a 3d model render of a human person, man, woman, car vehicle, bicycle, or boat",
    "10_Full_Scenes": "a complete 3d interior room scene or architectural exterior building scene",
}

MATERIAL_CATEGORY_PROMPTS: Dict[str, str] = {
    "01_Wood": "a wood material texture swatch, oak walnut parquet herringbone timber plank",
    "02_Marble_Stone": "a natural marble, travertine, granite, onyx, or stone slab material texture",
    "03_Paint_Plaster": "a wall paint, stucco, venetian plaster, limewash, or wallpaper texture material",
    "04_Fabric_Leather": "a woven textile fabric, boucle, velvet, linen, or leather upholstery material",
    "05_Metal": "a brushed metal, brass, bronze, chrome, steel, or oxidized copper material swatch",
    "06_Concrete_Terrazzo": "a raw architectural concrete, cement, or speckled terrazzo material texture",
    "07_Tiles_Ceramic": "a ceramic tile, porcelain mosaic, brick wall, or terracotta tile pattern material",
    "08_Glass_Water": "a clear glass, frosted fluted ribbed glass, mirror, or water surface material",
    "09_Ground_Nature": "a natural ground soil, grass turf, sand, gravel pebbles, or asphalt road texture",
    "10_Other_Materials": "a miscellaneous 3d shader material sphere or surface pattern",
}

AUTO_TAG_VOCAB: List[Tuple[str, str]] = [
    # Styles (16)
    ("modern", "modern contemporary interior style"),
    ("minimalist", "minimalist clean simple design"),
    ("japandi", "japandi warm natural minimalist design"),
    ("scandinavian", "scandinavian nordic light wood style"),
    ("classic", "classic traditional european furniture style"),
    ("neoclassic", "neoclassical molding luxury classic style"),
    ("luxury", "luxury high-end boutique interior design"),
    ("industrial", "industrial loft metal and raw wood style"),
    ("boho", "bohemian woven natural fiber style"),
    ("mid-century", "mid-century modern retro 1960s design"),
    ("art deco", "art deco geometric brass luxury style"),
    ("rustic", "rustic aged distressed natural timber style"),
    ("organic", "organic biomorphic soft sculptural form"),
    ("wabi-sabi", "wabi-sabi raw earthy imperfect texture"),
    ("vintage", "vintage antique heritage aesthetic"),
    ("futuristic", "futuristic avant-garde parametric form"),
    # Visual Materials & Finishes (38)
    ("boucle", "textured white cream boucle upholstery fabric"),
    ("velvet", "plush soft velvet fabric upholstery"),
    ("leather", "smooth or cognac leather upholstery"),
    ("suede", "matte brushed suede material"),
    ("linen", "woven natural linen textile"),
    ("fabric", "soft woven fabric upholstery"),
    ("wool", "cozy knitted wool textile"),
    ("wood", "natural solid wood grain finish"),
    ("oak", "light blonde natural oak wood"),
    ("walnut", "dark brown walnut wood grain"),
    ("teak", "warm golden teak timber wood"),
    ("ash wood", "pale ash wood grain"),
    ("rattan", "woven rattan wicker cane material"),
    ("cane", "perforated woven cane webbing"),
    ("marble", "veined natural marble stone"),
    ("travertine", "porous warm beige travertine limestone"),
    ("granite", "speckled granite stone"),
    ("onyx", "translucent layered onyx stone"),
    ("stone", "natural carved rough stone"),
    ("terrazzo", "speckled terrazzo stone aggregate"),
    ("concrete", "matte raw grey concrete cement"),
    ("plaster", "textured plaster stucco finish"),
    ("brass", "warm brushed gold brass metal"),
    ("gold", "shiny metallic gold finish"),
    ("bronze", "dark metallic bronze finish"),
    ("chrome", "reflective silver chrome stainless steel"),
    ("black metal", "matte black powder coated steel metal"),
    ("copper", "warm reddish copper metal"),
    ("glass", "transparent clear glass material"),
    ("smoked glass", "tinted dark smoked glass"),
    ("fluted glass", "ribbed reeded fluted translucent glass"),
    ("mirror", "reflective mirror surface"),
    ("ceramic", "glazed matte ceramic pottery"),
    ("porcelain", "smooth white porcelain material"),
    ("terracotta", "earthy baked clay terracotta"),
    ("matte", "smooth matte non-glossy surface"),
    ("glossy", "glossy lacquered polished surface"),
    ("chrome frame", "tubular metal frame structure"),
    # Forms, Shapes & Structure (34)
    ("curved", "curved rounded organic silhouette"),
    ("round", "circular round geometry shape"),
    ("oval", "oval pill shaped tabletop or frame"),
    ("rectangular", "clean rectangular boxy geometry"),
    ("square", "square symmetrical geometry"),
    ("modular", "modular sectional multi-piece arrangement"),
    ("fluted", "fluted ribbed vertical grooved surface"),
    ("slatted", "wooden slatted vertical slats pattern"),
    ("tufted", "button tufted quilted upholstery"),
    ("channel tufted", "vertical channel stitched upholstery"),
    ("linear", "long straight linear horizontal profile"),
    ("sculptural", "artistic sculptural statement piece"),
    ("minimal", "ultra slim minimal thin profile"),
    ("frameless", "clean frameless edge design"),
    ("arch", "curved arch silhouette"),
    ("cantilever", "cantilevered floating base design"),
    ("pedestal", "central sculptural pedestal base"),
    ("upholstered", "fully upholstered cushioned body"),
    ("open shelf", "open shelving display compartments"),
    ("glass door", "cabinet with transparent glass doors"),
    ("hanging", "suspended hanging ceiling fixture"),
    ("pendant", "hanging drop pendant design"),
    ("wall mounted", "wall mounted floating fixture"),
    ("freestanding", "standalone freestanding piece"),
    ("built-in", "recessed built-in architectural element"),
    ("low profile", "low-slung low profile furniture"),
    ("tall", "tall vertical elongated proportions"),
    ("asymmetrical", "modern asymmetrical composition"),
    ("geometric", "bold geometric lines and angles"),
    ("organic curve", "soft flowing curved contour"),
    ("layered", "multi-layered stacked tiered design"),
    ("mesh", "perforated metal mesh pattern"),
    ("woven", "braided or woven pattern"),
    ("set", "coordinated multi-item furniture or decor set"),
    # Dominant Visual Tones (12)
    ("white", "crisp white ivory tone"),
    ("beige", "warm beige cream sand color"),
    ("taupe", "muted warm grey taupe color"),
    ("grey", "neutral cool or warm grey tone"),
    ("black", "deep matte black charcoal color"),
    ("brown", "rich dark chocolate brown tone"),
    ("green", "olive sage or emerald green accent"),
    ("blue", "muted slate or navy blue color"),
    ("teal", "deep teal blue-green tone"),
    ("terracotta tone", "warm rust terracotta orange color"),
    ("warm tone", "warm cozy earthy palette"),
    ("monochrome", "black and white monochrome palette"),
]


def emit(obj: dict) -> None:
    """Write one JSON Line to stdout and flush immediately."""
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


class MissingAIDependencyError(RuntimeError):
    """Raised when optional AI dependencies (numpy / torch / open_clip) are missing."""


def _import_numpy():
    try:
        import numpy as np  # type: ignore
        return np
    except ImportError as exc:
        raise MissingAIDependencyError(
            "AI Search requires numpy & open_clip inside _ai_venv. "
            "Run _max_plugin\\setup_ai_search.bat to install."
        ) from exc


def _configure_cache_env(allow_network: bool) -> None:
    MODEL_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    os.environ["HF_HOME"] = str(MODEL_CACHE_DIR)
    os.environ["TORCH_HOME"] = str(MODEL_CACHE_DIR)
    os.environ["TRANSFORMERS_CACHE"] = str(MODEL_CACHE_DIR)
    os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    marker = MODEL_CACHE_DIR / ".model_cached"
    if not allow_network and marker.is_file():
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
    else:
        os.environ.pop("HF_HUB_OFFLINE", None)
        os.environ.pop("TRANSFORMERS_OFFLINE", None)


def _select_device(torch_mod) -> str:
    """Automatically pick CUDA (with sanity op check) or DirectML, falling back to CPU."""
    try:
        if torch_mod.cuda.is_available():
            _ = torch_mod.zeros(1, device="cuda")
            return "cuda"
    except Exception:
        pass
    try:
        import torch_directml  # type: ignore

        return str(torch_directml.device())
    except Exception:
        pass
    return "cpu"


class ClipEngine:
    """Lazy-loaded OpenCLIP ViT-B/32 encoder with automatic GPU/CPU fallback & offline cache."""

    def __init__(self, allow_network: bool = False) -> None:
        self.allow_network = allow_network
        self.torch = None
        self.np = None
        self.Image = None
        self.open_clip = None
        self.model = None
        self.preprocess = None
        self.tokenizer = None
        self.device = "cpu"
        self.is_cuda = False

    def load(self) -> None:
        if self.model is not None:
            return
        _configure_cache_env(self.allow_network)

        np = _import_numpy()
        import torch  # type: ignore
        import open_clip  # type: ignore
        from PIL import Image  # type: ignore

        self.np = np
        self.torch = torch
        self.open_clip = open_clip
        self.Image = Image
        self.device = _select_device(torch)
        self.is_cuda = (self.device == "cuda")

        emit({"type": "progress", "percent": 3, "message": f"Loading CLIP ({CLIP_MODEL_NAME}) on {self.device}..."})

        model, _train_tf, val_tf = open_clip.create_model_and_transforms(
            CLIP_MODEL_NAME,
            pretrained=CLIP_PRETRAINED,
            cache_dir=str(MODEL_CACHE_DIR),
        )
        model.eval()
        try:
            model = model.to(self.device)
        except Exception:
            self.device = "cpu"
            self.is_cuda = False
            model = model.to("cpu")

        self.model = model
        self.preprocess = val_tf
        self.tokenizer = open_clip.get_tokenizer(CLIP_MODEL_NAME)

        try:
            (MODEL_CACHE_DIR / ".model_cached").write_text(MODEL_TAG, encoding="utf-8")
        except OSError:
            pass

    def encode_images(self, image_paths: Sequence[Path]) -> Tuple[List[int], "np.ndarray"]:
        """Encode valid images in batches, returning (valid_indices, L2-normalized float16 array)."""
        self.load()
        assert self.torch is not None and self.np is not None and self.Image is not None
        torch = self.torch
        np = self.np

        tensors = []
        valid_indices: List[int] = []
        for idx, p in enumerate(image_paths):
            try:
                with self.Image.open(p) as im:
                    rgb = im.convert("RGB")
                    tensors.append(self.preprocess(rgb))
                    valid_indices.append(idx)
            except Exception:
                continue

        if not tensors:
            return [], np.zeros((0, 512), dtype=np.float16)

        batch = torch.stack(tensors).to(self.device)
        with torch.no_grad():
            if self.is_cuda:
                with torch.amp.autocast("cuda"):
                    feats = self.model.encode_image(batch)
            else:
                feats = self.model.encode_image(batch)
            feats = feats / feats.norm(dim=-1, keepdim=True)
            arr = feats.detach().float().cpu().numpy().astype(np.float16)
        return valid_indices, arr

    def encode_text(self, query: str) -> "np.ndarray":
        """Encode a natural language prompt into an L2-normalized float32 vector (1D)."""
        return self.encode_texts([query.strip()])[0]

    def encode_texts(self, prompts: Sequence[str], batch_size: int = 64) -> "np.ndarray":
        """Encode multiple prompts into L2-normalized float32 vectors of shape (N, D)."""
        self.load()
        assert self.torch is not None and self.np is not None
        torch = self.torch
        np = self.np
        clean_prompts = [str(p or "").strip() for p in prompts]
        if not clean_prompts:
            return np.zeros((0, 512), dtype=np.float32)

        chunks = []
        for start in range(0, len(clean_prompts), batch_size):
            batch_txt = clean_prompts[start : start + batch_size]
            tokens = self.tokenizer(batch_txt).to(self.device)
            with torch.no_grad():
                if self.is_cuda:
                    with torch.amp.autocast("cuda"):
                        feats = self.model.encode_text(tokens)
                else:
                    feats = self.model.encode_text(tokens)
                feats = feats / feats.norm(dim=-1, keepdim=True)
                chunks.append(feats.detach().float().cpu().numpy().astype(np.float32))
        return np.vstack(chunks) if len(chunks) > 1 else chunks[0]

    def encode_single_image(self, image_path: Path) -> "np.ndarray":
        """Encode one query image into an L2-normalized float32 vector (1D)."""
        self.load()
        assert self.torch is not None and self.Image is not None
        torch = self.torch
        with self.Image.open(image_path) as im:
            rgb = im.convert("RGB")
            tensor = self.preprocess(rgb).unsqueeze(0).to(self.device)
        with torch.no_grad():
            if self.is_cuda:
                with torch.amp.autocast("cuda"):
                    feats = self.model.encode_image(tensor)
            else:
                feats = self.model.encode_image(tensor)
            feats = feats / feats.norm(dim=-1, keepdim=True)
            return feats.detach().float().cpu().numpy()[0]


def _resolve_preview_abs(library_root: Path, rel_path: str) -> Path:
    rel_norm = str(rel_path or "").replace("\\", "/")
    p = Path(rel_norm)
    if p.is_absolute():
        return p
    cand_root = library_root / rel_norm
    if cand_root.is_file():
        return cand_root
    cand_plug = PLUGIN_DIR / rel_norm
    if cand_plug.is_file():
        return cand_plug
    return cand_root


def collect_preview_entries(library_root: Path, limit_blocks: int = 0) -> List[Tuple[str, str, Path]]:
    """
    Collect (item_id, rel_path, abs_path) from library_index.json, assets_index.json (materials),
    and active records in telegram_cloud_index.json.
    """
    entries: List[Tuple[str, str, Path]] = []
    seen_items = 0

    local_idx = library_root / "library_index.json"
    if local_idx.is_file():
        data = json.loads(local_idx.read_text(encoding="utf-8"))
        for blk in data.get("blocks", []):
            if limit_blocks > 0 and seen_items >= limit_blocks:
                return entries
            bid = blk.get("id", "")
            previews = blk.get("preview_images") or []
            if not bid or not previews:
                continue
            seen_items += 1
            for rel in previews:
                rel_norm = str(rel).replace("\\", "/")
                abs_p = _resolve_preview_abs(library_root, rel_norm)
                if abs_p.is_file():
                    entries.append((bid, rel_norm, abs_p))

    if ASSETS_INDEX_PATH.is_file():
        adata = json.loads(ASSETS_INDEX_PATH.read_text(encoding="utf-8"))
        for asset in adata.get("assets", []):
            if limit_blocks > 0 and seen_items >= limit_blocks:
                return entries
            if asset.get("asset_type") != "material":
                continue
            aid = asset.get("id", "")
            previews = asset.get("preview_images") or []
            if not aid or not previews:
                continue
            seen_items += 1
            for rel in previews:
                rel_norm = str(rel).replace("\\", "/")
                abs_p = _resolve_preview_abs(library_root, rel_norm)
                if abs_p.is_file():
                    entries.append((aid, rel_norm, abs_p))

    if CLOUD_INDEX_PATH.is_file():
        cdata = json.loads(CLOUD_INDEX_PATH.read_text(encoding="utf-8"))
        for cb in cdata.get("blocks", []):
            if limit_blocks > 0 and seen_items >= limit_blocks:
                return entries
            if cb.get("downloaded_local_id") or cb.get("hidden"):
                continue
            bid = cb.get("cloud_id") or cb.get("id") or ""
            previews = cb.get("preview_images") or []
            if not bid or not previews:
                continue
            seen_items += 1
            for rel in previews:
                rel_norm = str(rel).replace("\\", "/")
                abs_p = _resolve_preview_abs(library_root, rel_norm)
                if abs_p.is_file():
                    entries.append((bid, rel_norm, abs_p))

    return entries


def _load_existing_npz(npz_path: Path) -> Tuple[Dict[str, Tuple[str, str, float, object]], int]:
    """Load existing clip_embeddings.npz into dict key -> (block_id, rel_path, mtime, vec_f16)."""
    np = _import_numpy()

    if not npz_path.is_file():
        return {}, 0
    try:
        data = np.load(npz_path, allow_pickle=False)
        tag = str(data["model_tag"][0]) if "model_tag" in data and len(data["model_tag"]) > 0 else ""
        if tag != MODEL_TAG:
            return {}, 0
        keys = data["keys"]
        bids = data["block_ids"]
        rels = data["rel_paths"]
        mtimes = data["mtimes"]
        embs = data["embeddings"]
        cache: Dict[str, Tuple[str, str, float, object]] = {}
        for i in range(len(keys)):
            cache[str(keys[i])] = (str(bids[i]), str(rels[i]), float(mtimes[i]), embs[i])
        return cache, len(cache)
    except Exception:
        return {}, 0


def build_index(
    engine: ClipEngine,
    library_root: Path,
    embeddings_path: Path,
    limit_blocks: int = 0,
    rebuild_all: bool = False,
) -> dict:
    """Incrementally build or update clip_embeddings.npz."""
    np = _import_numpy()

    emit({"type": "progress", "percent": 1, "message": "Scanning library previews..."})
    candidates = collect_preview_entries(library_root, limit_blocks=limit_blocks)
    existing_map = {} if rebuild_all else _load_existing_npz(embeddings_path)[0]

    reused_records: List[Tuple[str, str, str, float, object]] = []
    to_encode: List[Tuple[str, str, str, float, Path]] = []

    for bid, rel, abs_p in candidates:
        key = f"{bid}::{rel}"
        try:
            mtime = abs_p.stat().st_mtime
        except OSError:
            continue
        prev = existing_map.get(key)
        if prev is not None and abs(prev[2] - mtime) < 1e-3:
            reused_records.append((key, bid, rel, mtime, prev[3]))
        else:
            to_encode.append((key, bid, rel, mtime, abs_p))

    newly_encoded = 0
    failed = 0
    new_records: List[Tuple[str, str, str, float, object]] = []

    if to_encode:
        engine.load()
        batch_size = 32 if engine.is_cuda else 16
        total_new = len(to_encode)
        for start in range(0, total_new, batch_size):
            chunk = to_encode[start : start + batch_size]
            paths = [item[4] for item in chunk]
            valid_idxs, arr = engine.encode_images(paths)
            valid_set = set(valid_idxs)
            arr_pos = {idx_in_chunk: i for i, idx_in_chunk in enumerate(valid_idxs)}
            for i_chunk, (key, bid, rel, mtime, _abs_p) in enumerate(chunk):
                if i_chunk in valid_set:
                    new_records.append((key, bid, rel, mtime, arr[arr_pos[i_chunk]]))
                    newly_encoded += 1
                else:
                    failed += 1
            done = min(total_new, start + batch_size)
            pct = 5 + int((done / total_new) * 90)
            emit(
                {
                    "type": "progress",
                    "percent": pct,
                    "message": f"Indexing previews: {done}/{total_new} new image(s)...",
                }
            )
    else:
        emit({"type": "progress", "percent": 95, "message": "All preview images already indexed."})

    # If doing a partial test with --limit, preserve any unrelated existing entries too
    if limit_blocks > 0 and existing_map and not rebuild_all:
        cur_keys = {r[0] for r in reused_records} | {r[0] for r in new_records}
        for k, (bid, rel, mtime, vec) in existing_map.items():
            if k not in cur_keys:
                reused_records.append((k, bid, rel, mtime, vec))

    all_records = reused_records + new_records
    emit({"type": "progress", "percent": 97, "message": "Saving compressed embeddings..."})

    embeddings_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = embeddings_path.with_name(embeddings_path.stem + ".tmp.npz")

    if all_records:
        keys_arr = np.array([r[0] for r in all_records], dtype=str)
        bids_arr = np.array([r[1] for r in all_records], dtype=str)
        rels_arr = np.array([r[2] for r in all_records], dtype=str)
        mtimes_arr = np.array([r[3] for r in all_records], dtype=np.float64)
        embs_arr = np.vstack([r[4] for r in all_records]).astype(np.float16)
    else:
        keys_arr = np.array([], dtype=str)
        bids_arr = np.array([], dtype=str)
        rels_arr = np.array([], dtype=str)
        mtimes_arr = np.array([], dtype=np.float64)
        embs_arr = np.zeros((0, 512), dtype=np.float16)

    np.savez_compressed(
        tmp_path,
        model_tag=np.array([MODEL_TAG], dtype=str),
        keys=keys_arr,
        block_ids=bids_arr,
        rel_paths=rels_arr,
        mtimes=mtimes_arr,
        embeddings=embs_arr,
    )
    os.replace(tmp_path, embeddings_path)

    unique_blocks = len({r[1] for r in all_records})
    # Keep color_palette_cache.json in sync incrementally whenever visual index builds
    if limit_blocks == 0 or not COLOR_PALETTE_CACHE_PATH.is_file():
        try:
            extract_colors_index(
                library_root=library_root,
                cache_path=COLOR_PALETTE_CACHE_PATH,
                limit_blocks=limit_blocks,
                rebuild_all=rebuild_all,
                emit_done=False,
            )
        except Exception:
            pass

    emit({"type": "progress", "percent": 100, "message": "AI Visual & Color Index up to date."})
    return {
        "type": "index_done",
        "indexed_blocks": unique_blocks,
        "indexed_images": len(all_records),
        "newly_encoded": newly_encoded,
        "skipped_existing": len(reused_records),
        "failed": failed,
        "embeddings_path": str(embeddings_path),
        "device": engine.device,
    }


# ---------------------------------------------------------------------------
# Feature 3: Architectural Color Palette Extraction (Pillow + NumPy)
# ---------------------------------------------------------------------------

def _classify_rgb_to_palette(r: float, g: float, b: float) -> str:
    """Map an RGB centroid (0..255) into one of the 11 ARCHITECTURAL_PALETTE names."""
    rf, gf, bf = max(0.0, min(1.0, r / 255.0)), max(0.0, min(1.0, g / 255.0)), max(0.0, min(1.0, b / 255.0))
    h, s, v = colorsys.rgb_to_hsv(rf, gf, bf)
    h_deg = h * 360.0

    if v < 0.24 or (v < 0.30 and s < 0.18):
        return "Charcoal/Black"

    if s < 0.14:
        if v >= 0.80:
            return "White/Ivory"
        if v >= 0.62 and (r - b) > 8.0:
            return "Warm Beige/Cream"
        return "Warm Grey/Taupe"

    # Warm wood, cream, beige, oak, walnut, gold, brass (10..58 deg)
    if 10.0 <= h_deg <= 58.0:
        if v >= 0.78 and s < 0.34:
            return "Warm Beige/Cream"
        if h_deg >= 38.0 and s >= 0.38 and v >= 0.48:
            return "Brass/Gold"
        if v < 0.44:
            return "Walnut/Dark Wood"
        if h_deg < 24.0 and s >= 0.50 and v >= 0.35:
            return "Terracotta/Rust"
        if s >= 0.20:
            return "Natural Oak/Tan"
        return "Warm Grey/Taupe"

    # Reds / Rust / Terracotta / Pink
    if h_deg < 10.0 or h_deg >= 340.0:
        if v < 0.42 and s < 0.55:
            return "Walnut/Dark Wood"
        if s >= 0.32 and v >= 0.30 and (h_deg <= 18.0 or h_deg >= 352.0):
            return "Terracotta/Rust"
        return "Pastel/Other"

    # Greens / Olive / Sage (58..165 deg)
    if 58.0 < h_deg <= 165.0:
        return "Olive/Sage Green"

    # Blues / Teals (165..255 deg)
    if 165.0 < h_deg <= 255.0:
        if v >= 0.76 and s < 0.28:
            return "Pastel/Other"
        return "Muted Blue/Teal"

    # Violet / Magenta / Pastel
    return "Pastel/Other"


def extract_dominant_colors(image_path: Path) -> Tuple[List[str], List[str]]:
    """
    Extract 1-2 architectural palette labels + top 3 dominant RGB hex codes from preview image.
    Excludes outer 8% border, studio white backgrounds (R>238 & G>238 & B>238), and shadow noise (<18).
    """
    np = _import_numpy()
    from PIL import Image  # type: ignore

    if not image_path.is_file():
        return [], []

    try:
        with Image.open(image_path) as im:
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[3])
                rgb_im = bg
            else:
                rgb_im = im.convert("RGB")

            w, h = rgb_im.size
            if w >= 20 and h >= 20:
                crop_box = (
                    int(round(w * 0.08)),
                    int(round(h * 0.08)),
                    max(int(round(w * 0.08)) + 4, int(round(w * 0.92))),
                    max(int(round(h * 0.08)) + 4, int(round(h * 0.92))),
                )
                rgb_im = rgb_im.crop(crop_box)

            resamp_ns = getattr(Image, "Resampling", Image)
            small = rgb_im.resize((64, 64), resamp_ns.LANCZOS)
            arr = np.asarray(small, dtype=np.float32).reshape(-1, 3)
    except Exception:
        return [], []

    if arr.shape[0] == 0:
        return [], []

    not_white_studio = ~((arr[:, 0] > 238.0) & (arr[:, 1] > 238.0) & (arr[:, 2] > 238.0))
    not_shadow = ~((arr[:, 0] < 18.0) & (arr[:, 1] < 18.0) & (arr[:, 2] < 18.0))
    fg = arr[not_white_studio & not_shadow]

    # Relax filter only if image is genuinely pure white or pure black object
    if fg.shape[0] < max(20, int(arr.shape[0] * 0.03)):
        fg = arr[~((arr[:, 0] > 249.0) & (arr[:, 1] > 249.0) & (arr[:, 2] > 249.0))]
        if fg.shape[0] < 12:
            fg = arr

    k = min(3, fg.shape[0])
    if k <= 0:
        return [], []
    if fg.shape[0] <= k:
        centroids = fg
        counts = np.ones(fg.shape[0], dtype=np.float32)
    else:
        # Deterministic quantile initialization along luminance for repeatable clustering
        lum = fg[:, 0] * 0.299 + fg[:, 1] * 0.587 + fg[:, 2] * 0.114
        order = np.argsort(lum)
        init_idxs = np.linspace(0, len(order) - 1, k, dtype=int)
        centroids = fg[order[init_idxs]].copy()
        labels = np.zeros(fg.shape[0], dtype=np.int32)
        for _ in range(8):
            dists = ((fg[:, None, :] - centroids[None, :, :]) ** 2).sum(axis=2)
            new_labels = np.argmin(dists, axis=1)
            if np.array_equal(new_labels, labels):
                break
            labels = new_labels
            for c_i in range(k):
                mask = labels == c_i
                if np.any(mask):
                    centroids[c_i] = fg[mask].mean(axis=0)
        counts = np.bincount(labels, minlength=k).astype(np.float32)

    total_px = float(max(1.0, counts.sum()))
    ranked = sorted(range(k), key=lambda i: float(counts[i]), reverse=True)

    dominant_hex: List[str] = []
    palette_names: List[str] = []
    for idx_pos, ci in enumerate(ranked):
        r, g, b = [int(round(max(0.0, min(255.0, float(v))))) for v in centroids[ci]]
        dominant_hex.append(f"#{r:02X}{g:02X}{b:02X}")
        share = float(counts[ci]) / total_px
        if idx_pos == 0 or (len(palette_names) < 2 and share >= 0.18):
            pname = _classify_rgb_to_palette(float(r), float(g), float(b))
            if pname not in palette_names:
                palette_names.append(pname)

    return palette_names[:2], dominant_hex[:3]


def _collect_primary_previews_by_id(library_root: Path, limit_blocks: int = 0) -> List[Tuple[str, Path]]:
    """Collect one primary preview image path per unique block/material id."""
    out: List[Tuple[str, Path]] = []
    seen_ids: Set[str] = set()

    def _add_list(items: Sequence[dict], id_key: str, skip_hidden: bool = False) -> None:
        for obj in items:
            if limit_blocks > 0 and len(out) >= limit_blocks:
                return
            if skip_hidden and (obj.get("downloaded_local_id") or obj.get("hidden")):
                continue
            bid = obj.get(id_key) or obj.get("id") or ""
            if not bid or bid in seen_ids:
                continue
            for rel in obj.get("preview_images") or ():
                abs_p = _resolve_preview_abs(library_root, str(rel))
                if abs_p.is_file():
                    seen_ids.add(bid)
                    out.append((bid, abs_p))
                    break

    local_idx = library_root / "library_index.json"
    if local_idx.is_file():
        _add_list(json.loads(local_idx.read_text(encoding="utf-8")).get("blocks", []), "id")
    if ASSETS_INDEX_PATH.is_file():
        mats = [a for a in json.loads(ASSETS_INDEX_PATH.read_text(encoding="utf-8")).get("assets", []) if a.get("asset_type") == "material"]
        _add_list(mats, "id")
    if CLOUD_INDEX_PATH.is_file():
        _add_list(json.loads(CLOUD_INDEX_PATH.read_text(encoding="utf-8")).get("blocks", []), "cloud_id", skip_hidden=True)

    return out


def extract_colors_index(
    library_root: Path,
    cache_path: Path = COLOR_PALETTE_CACHE_PATH,
    limit_blocks: int = 0,
    rebuild_all: bool = False,
    emit_done: bool = True,
) -> dict:
    """Incrementally extract dominant architectural colors for blocks & materials into color_palette_cache.json."""
    existing_items: Dict[str, dict] = {}
    if not rebuild_all and cache_path.is_file():
        try:
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            existing_items = dict(raw.get("items") or {})
        except Exception:
            existing_items = {}

    candidates = _collect_primary_previews_by_id(library_root, limit_blocks=limit_blocks)
    out_items: Dict[str, dict] = {}
    newly_processed = 0
    total = max(1, len(candidates))

    for i, (bid, abs_p) in enumerate(candidates):
        try:
            st = abs_p.stat()
            mtime = float(st.st_mtime)
        except OSError:
            continue
        prev = existing_items.get(bid)
        if isinstance(prev, dict) and abs(float(prev.get("mtime", -1.0)) - mtime) < 1e-3 and prev.get("colors"):
            out_items[bid] = prev
            continue

        colors, dom_hex = extract_dominant_colors(abs_p)
        out_items[bid] = {
            "mtime": mtime,
            "colors": colors,
            "hex": dom_hex,
        }
        newly_processed += 1
        if emit_done and (i % 50 == 0 or i + 1 == total):
            emit({"type": "progress", "percent": round(5 + ((i + 1) / total) * 90, 1), "message": f"Extracting architectural colors ({i + 1}/{total})..."})

    if limit_blocks > 0 and existing_items and not rebuild_all:
        for k, v in existing_items.items():
            if k not in out_items:
                out_items[k] = v

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "items": out_items}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, cache_path)

    res = {
        "type": "colors_done",
        "total_items": len(out_items),
        "newly_processed": newly_processed,
        "cache_path": str(cache_path),
    }
    if emit_done:
        emit({"type": "progress", "percent": 100, "message": "Color palette index ready."})
        emit(res)
    return res


# ---------------------------------------------------------------------------
# Feature 1: Zero-Shot CLIP Auto-Categorize & Auto-Tag
# ---------------------------------------------------------------------------

_NUMERIC_3DSKY_NAME_RE = re.compile(r"^\d{3,10}(?:\.[0-9a-f]{6,16})?(?:[_\-\s]+\d+)?$", re.IGNORECASE)
_MULTI_PART_RAR_RE = re.compile(r"^(.+?)(\.part0*1\.rar)$", re.IGNORECASE)
_ANY_PART_RAR_RE = re.compile(r"^(.+?)(\.part\d+\.rar)$", re.IGNORECASE)


def _is_ambiguous_item(item: dict, asset_type: str) -> bool:
    name = str(item.get("name") or "").strip()
    tags = item.get("tags") or []
    cat = str(item.get("category") or "").strip()
    if cat in ("", "_99_Needs_Visual_Check") or (asset_type == "material" and cat == "10_Other_Materials"):
        return True
    if len(tags) < 2:
        return True
    if _NUMERIC_3DSKY_NAME_RE.match(name):
        return True
    return False


def _move_local_block_safely(library_root: Path, blk: dict, target_cat: str) -> Dict[str, str]:
    """Safely move local block files/folders into target_cat (No Overwrite, preserving id)."""
    preview_remap: Dict[str, str] = {}
    if blk.get("category") == target_cat or target_cat not in BLOCK_CATEGORIES:
        return preview_remap

    dest_dir = library_root / target_cat
    dest_dir.mkdir(parents=True, exist_ok=True)
    used_names = {p.name.lower() for p in dest_dir.iterdir()}

    if blk.get("entry_type") == "max_folder":
        old_rel = str(blk.get("folder_path") or "").replace("\\", "/")
        src_dir = library_root / old_rel
        if not src_dir.is_dir():
            return preview_remap
        orig_name = src_dir.name
        dup_i = 0
        while True:
            cand_name = orig_name if dup_i == 0 else f"{orig_name}_dup{dup_i}"
            if cand_name.lower() not in used_names:
                break
            dup_i += 1
        dst_dir = dest_dir / cand_name
        shutil.move(str(src_dir), str(dst_dir))
        new_folder_rel = str(dst_dir.relative_to(library_root)).replace("\\", "/")
        old_pref = f"{old_rel.rstrip('/')}/"
        new_pref = f"{new_folder_rel}/"
        blk["name"] = cand_name
        blk["category"] = target_cat
        blk["folder_path"] = new_folder_rel
        if isinstance(blk.get("archive_path"), str) and blk["archive_path"].startswith(old_pref):
            blk["archive_path"] = new_pref + blk["archive_path"][len(old_pref):]
        new_prevs: List[str] = []
        for p in blk.get("preview_images") or ():
            pn = str(p).replace("\\", "/")
            if pn.startswith(old_pref):
                np_rel = new_pref + pn[len(old_pref):]
                preview_remap[pn] = np_rel
                new_prevs.append(np_rel)
            else:
                new_prevs.append(pn)
        blk["preview_images"] = new_prevs
        return preview_remap

    arc_rel = str(blk.get("archive_path") or "").replace("\\", "/")
    arc_src = library_root / arc_rel
    if not arc_src.is_file():
        return preview_remap

    m1 = _MULTI_PART_RAR_RE.match(arc_src.name)
    m_any = _ANY_PART_RAR_RE.match(arc_src.name)
    if m1:
        base_stem = m1.group(1)
    elif m_any:
        base_stem = m_any.group(1)
    else:
        base_stem = arc_src.stem
    arch_parts = [arc_src]
    if re.match(r"^.+?\.part\d+\.rar$", arc_src.name, re.IGNORECASE):
        for sib in sorted(arc_src.parent.iterdir()):
            if sib.is_file() and sib != arc_src and sib.name.lower().startswith(base_stem.lower() + ".part") and sib.suffix.lower() == ".rar":
                arch_parts.append(sib)

    preview_pairs: List[Tuple[Path, str, str]] = []
    for prel in blk.get("preview_images") or ():
        pn = str(prel).replace("\\", "/")
        pabs = library_root / pn
        if not pabs.is_file():
            continue
        suf = ""
        if pabs.stem.lower().startswith(base_stem.lower()):
            suf = pabs.stem[len(base_stem):]
        elif preview_pairs:
            suf = f"_{len(preview_pairs)}"
        preview_pairs.append((pabs, suf, pn))

    dup_i = 0
    while True:
        cand_stem = base_stem if dup_i == 0 else f"{base_stem}_dup{dup_i}"
        cand_moves: List[Tuple[Path, Path, str, str]] = []
        proposed_l: List[str] = []
        for part_p in arch_parts:
            m_p = _ANY_PART_RAR_RE.match(part_p.name)
            part_suf = m_p.group(2) if m_p else part_p.suffix
            new_fn = f"{cand_stem}{part_suf}"
            cand_moves.append((part_p, dest_dir / new_fn, "arch", ""))
            proposed_l.append(new_fn.lower())
        for img_p, img_suf, old_prel in preview_pairs:
            new_im = f"{cand_stem}{img_suf}{img_p.suffix}"
            cand_moves.append((img_p, dest_dir / new_im, "img", old_prel))
            proposed_l.append(new_im.lower())
        if len(proposed_l) == len(set(proposed_l)) and not any(n in used_names for n in proposed_l):
            break
        dup_i += 1

    new_primary_rel = ""
    new_previews_rel: List[str] = []
    for src_f, dst_f, kind, old_prel in cand_moves:
        shutil.move(str(src_f), str(dst_f))
        rel_d = str(dst_f.relative_to(library_root)).replace("\\", "/")
        if kind == "arch" and not new_primary_rel:
            new_primary_rel = rel_d
        elif kind == "img":
            new_previews_rel.append(rel_d)
            if old_prel:
                preview_remap[old_prel] = rel_d

    blk["name"] = cand_stem
    blk["category"] = target_cat
    blk["archive_path"] = new_primary_rel
    blk["preview_images"] = new_previews_rel
    return preview_remap


def _remap_embeddings_paths(embeddings_path: Path, preview_remap: Dict[str, str], library_root: Path) -> None:
    if not preview_remap or not embeddings_path.is_file():
        return
    np = _import_numpy()

    with np.load(embeddings_path, allow_pickle=False) as data:
        model_tag = data["model_tag"].copy()
        keys = [str(x) for x in data["keys"]]
        bids = [str(x) for x in data["block_ids"]]
        rels = [str(x) for x in data["rel_paths"]]
        mtimes = data["mtimes"].copy()
        embs = data["embeddings"].copy()

    changed = False
    for i, old_rel in enumerate(rels):
        norm = old_rel.replace("\\", "/")
        new_rel = preview_remap.get(norm)
        if new_rel and new_rel != norm:
            rels[i] = new_rel
            keys[i] = f"{bids[i]}::{new_rel}"
            abs_p = library_root / new_rel
            if abs_p.is_file():
                try:
                    mtimes[i] = float(abs_p.stat().st_mtime)
                except OSError:
                    pass
            changed = True

    if changed:
        tmp_path = embeddings_path.with_name(embeddings_path.stem + ".tmp.npz")
        if tmp_path.exists():
            tmp_path.unlink()
        np.savez_compressed(
            tmp_path,
            model_tag=model_tag,
            keys=np.array(keys, dtype=str),
            block_ids=np.array(bids, dtype=str),
            rel_paths=np.array(rels, dtype=str),
            mtimes=mtimes,
            embeddings=embs,
        )
        os.replace(tmp_path, embeddings_path)


def run_auto_classify(
    engine: ClipEngine,
    library_root: Path,
    embeddings_path: Path,
    mode: str = "tags_only",
    scope: str = "ambiguous",
    asset_type: str = "block",
    min_confidence: float = 0.23,
    limit_blocks: int = 0,
    dry_run: bool = False,
) -> dict:
    """
    Zero-shot CLIP visual tagging & categorization for blocks and/or materials.
    """
    np = _import_numpy()

    if not embeddings_path.is_file():
        build_index(engine=engine, library_root=library_root, embeddings_path=embeddings_path)
    else:
        # Incrementally index any missing previews if not in fast smoke-limit test
        if limit_blocks == 0:
            existing_map, _ = _load_existing_npz(embeddings_path)
            candidates = collect_preview_entries(library_root)
            if any(f"{bid}::{rel}" not in existing_map for bid, rel, _ap in candidates):
                build_index(engine=engine, library_root=library_root, embeddings_path=embeddings_path)

    emit({"type": "progress", "percent": 10, "message": "Loading CLIP embeddings & encoding taxonomy prompts..."})

    block_cat_list = list(BLOCK_CATEGORIES)
    mat_cat_list = list(MATERIAL_CATEGORIES)
    block_cat_embs = engine.encode_texts([BLOCK_CATEGORY_PROMPTS[c] for c in block_cat_list])
    mat_cat_embs = engine.encode_texts([MATERIAL_CATEGORY_PROMPTS[c] for c in mat_cat_list])
    tag_names = [t[0] for t in AUTO_TAG_VOCAB]
    tag_embs = engine.encode_texts([t[1] for t in AUTO_TAG_VOCAB])

    with np.load(embeddings_path, allow_pickle=False) as data:
        emb_bids = [str(x) for x in data["block_ids"]]
        emb_mat = data["embeddings"].astype(np.float32)

    # Map block_id -> first/primary L2-normalized embedding vector
    vec_by_id: Dict[str, np.ndarray] = {}
    for bid, vec in zip(emb_bids, emb_mat):
        if bid not in vec_by_id:
            vec_by_id[bid] = vec

    targets: List[Tuple[str, str, dict]] = []  # (origin: "local_block"|"local_mat"|"cloud", atype, dict_ref)

    local_idx_path = library_root / "library_index.json"
    local_data = None
    if asset_type in ("block", "all") and local_idx_path.is_file():
        local_data = json.loads(local_idx_path.read_text(encoding="utf-8"))
        for b in local_data.get("blocks", []):
            targets.append(("local_block", "block", b))

    assets_data = None
    if asset_type in ("material", "all") and ASSETS_INDEX_PATH.is_file():
        assets_data = json.loads(ASSETS_INDEX_PATH.read_text(encoding="utf-8"))
        for a in assets_data.get("assets", []):
            if a.get("asset_type") == "material":
                targets.append(("local_mat", "material", a))

    cloud_data = None
    if CLOUD_INDEX_PATH.is_file():
        cloud_data = json.loads(CLOUD_INDEX_PATH.read_text(encoding="utf-8"))
        for cb in cloud_data.get("blocks", []):
            if cb.get("downloaded_local_id") or cb.get("hidden"):
                continue
            cb_atype = cb.get("asset_type") or "block"
            if asset_type != "all" and cb_atype != asset_type:
                continue
            if cb_atype in ("block", "material"):
                targets.append(("cloud", cb_atype, cb))

    filtered_targets: List[Tuple[str, str, dict, np.ndarray]] = []
    for origin, atype, obj in targets:
        bid = obj.get("cloud_id") if origin == "cloud" else obj.get("id")
        if not bid or bid not in vec_by_id:
            continue
        if scope == "ambiguous" and not _is_ambiguous_item(obj, atype):
            continue
        filtered_targets.append((origin, atype, obj, vec_by_id[bid]))
        if limit_blocks > 0 and len(filtered_targets) >= limit_blocks:
            break

    total_n = len(filtered_targets)
    if total_n == 0:
        res = {
            "type": "classify_done",
            "mode": mode,
            "scope": scope,
            "asset_type": asset_type,
            "scanned": 0,
            "updated_tags": 0,
            "updated_categories": 0,
            "moved_local": 0,
            "dry_run": dry_run,
            "samples": [],
        }
        emit({"type": "progress", "percent": 100, "message": "No matching items needed AI classification."})
        emit(res)
        return res

    vecs = np.vstack([t[3] for t in filtered_targets])
    tag_scores_all = vecs @ tag_embs.T
    blk_cat_scores_all = vecs @ block_cat_embs.T
    mat_cat_scores_all = vecs @ mat_cat_embs.T

    updated_tags = 0
    updated_categories = 0
    moved_local = 0
    preview_remap: Dict[str, str] = {}
    samples: List[dict] = []
    local_changed = False
    cloud_changed = False
    assets_changed = False

    for idx_t, (origin, atype, obj, _v) in enumerate(filtered_targets):
        if idx_t % 100 == 0 or idx_t + 1 == total_n:
            emit({"type": "progress", "percent": round(20 + ((idx_t + 1) / total_n) * 75, 1), "message": f"AI classifying {idx_t + 1}/{total_n} items..."})

        # Pick top 4-6 tags >= min_confidence, preserving existing user tags
        t_row = tag_scores_all[idx_t]
        top_tag_idxs = np.argsort(t_row)[::-1][:10]
        picked_tags = [tag_names[int(ti)] for ti in top_tag_idxs if float(t_row[int(ti)]) >= min_confidence][:6]
        cur_tags = list(obj.get("tags") or [])
        seen_tags = {str(t).strip().lower() for t in cur_tags if str(t).strip()}
        added_here: List[str] = []
        for nt in picked_tags:
            if nt.lower() not in seen_tags:
                seen_tags.add(nt.lower())
                cur_tags.append(nt)
                added_here.append(nt)
        if added_here:
            updated_tags += 1
            if not dry_run:
                obj["tags"] = cur_tags
                if origin == "local_block":
                    local_changed = True
                elif origin == "local_mat":
                    assets_changed = True
                else:
                    cloud_changed = True

        # Optional category assignment
        new_cat = ""
        cat_score = 0.0
        if mode == "tags_and_category":
            if atype == "block":
                c_row = blk_cat_scores_all[idx_t]
                best_ci = int(np.argmax(c_row))
                cat_score = float(c_row[best_ci])
                cand_cat = block_cat_list[best_ci]
            else:
                c_row = mat_cat_scores_all[idx_t]
                best_ci = int(np.argmax(c_row))
                cat_score = float(c_row[best_ci])
                cand_cat = mat_cat_list[best_ci]

            if cat_score >= min_confidence and cand_cat != obj.get("category"):
                new_cat = cand_cat
                updated_categories += 1
                if not dry_run:
                    if origin == "cloud":
                        obj["category"] = cand_cat
                        if atype == "material":
                            obj["subcategory"] = cand_cat
                        cloud_changed = True
                    elif origin == "local_block":
                        rmap = _move_local_block_safely(library_root, obj, cand_cat)
                        if rmap:
                            preview_remap.update(rmap)
                            moved_local += 1
                        else:
                            obj["category"] = cand_cat
                        local_changed = True

        if len(samples) < 8:
            samples.append({
                "id": obj.get("cloud_id") or obj.get("id"),
                "name": obj.get("name", ""),
                "added_tags": added_here,
                "suggested_category": new_cat or obj.get("category", ""),
                "category_score": round(cat_score, 3),
            })

    if not dry_run:
        if local_changed and local_data is not None:
            tmp = local_idx_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(local_data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, local_idx_path)
        if assets_changed and assets_data is not None:
            tmp = ASSETS_INDEX_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(assets_data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, ASSETS_INDEX_PATH)
        if cloud_changed and cloud_data is not None:
            tmp = CLOUD_INDEX_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(cloud_data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, CLOUD_INDEX_PATH)
        if preview_remap:
            _remap_embeddings_paths(embeddings_path, preview_remap, library_root)

    res = {
        "type": "classify_done",
        "mode": mode,
        "scope": scope,
        "asset_type": asset_type,
        "scanned": total_n,
        "updated_tags": updated_tags,
        "updated_categories": updated_categories,
        "moved_local": moved_local,
        "dry_run": dry_run,
        "samples": samples,
    }
    emit({"type": "progress", "percent": 100, "message": "AI classification & tagging complete."})
    emit(res)
    return res


# ---------------------------------------------------------------------------
# Feature 2: Fast NumPy CLIP Visual Duplicate Finder
# ---------------------------------------------------------------------------

def run_find_visual_duplicates(
    library_root: Path,
    embeddings_path: Path,
    threshold: float = 0.96,
    asset_type: str = "all",
    max_groups: int = 120,
) -> dict:
    """
    Fast NumPy cosine matrix search across normalized clip_embeddings.npz vectors
    to cluster near-identical blocks/materials (>= threshold) without touching disk or UI thread.
    """
    np = _import_numpy()

    if not embeddings_path.is_file():
        raise FileNotFoundError("AI visual index not built yet. Run Rebuild / Update AI Visual & Color Index first.")

    emit({"type": "progress", "percent": 10, "message": "Loading active library & CLIP vectors..."})
    meta_by_id: Dict[str, dict] = {}

    local_idx = library_root / "library_index.json"
    if local_idx.is_file():
        for b in json.loads(local_idx.read_text(encoding="utf-8")).get("blocks", []):
            bid = b.get("id", "")
            if bid:
                meta_by_id[bid] = {
                    "id": bid,
                    "source": "local",
                    "asset_type": "block",
                    "name": b.get("name", ""),
                    "category": b.get("category", ""),
                    "file_size_mb": b.get("file_size_mb", 0),
                    "preview_images": b.get("preview_images") or [],
                }

    if ASSETS_INDEX_PATH.is_file():
        for a in json.loads(ASSETS_INDEX_PATH.read_text(encoding="utf-8")).get("assets", []):
            if a.get("asset_type") != "material":
                continue
            aid = a.get("id", "")
            if aid:
                meta_by_id[aid] = {
                    "id": aid,
                    "source": "local",
                    "asset_type": "material",
                    "name": a.get("name", ""),
                    "category": a.get("category", ""),
                    "file_size_mb": a.get("file_size_mb", 0),
                    "preview_images": a.get("preview_images") or [],
                }

    if CLOUD_INDEX_PATH.is_file():
        for cb in json.loads(CLOUD_INDEX_PATH.read_text(encoding="utf-8")).get("blocks", []):
            if cb.get("downloaded_local_id") or cb.get("hidden"):
                continue
            cid = cb.get("cloud_id") or cb.get("id") or ""
            atype = cb.get("asset_type") or "block"
            if cid and atype in ("block", "material"):
                meta_by_id[cid] = {
                    "id": cid,
                    "source": "cloud",
                    "asset_type": atype,
                    "name": cb.get("name", ""),
                    "category": cb.get("category", ""),
                    "channel_title": cb.get("channel_title", "Telegram"),
                    "file_size_mb": cb.get("file_size_mb", 0),
                    "preview_images": cb.get("preview_images") or [],
                }

    with np.load(embeddings_path, allow_pickle=False) as data:
        emb_bids = [str(x) for x in data["block_ids"]]
        emb_mat = data["embeddings"].astype(np.float32)

    by_type_ids: Dict[str, List[str]] = defaultdict(list)
    by_type_vecs: Dict[str, List[np.ndarray]] = defaultdict(list)
    seen_ids: Set[str] = set()

    for bid, vec in zip(emb_bids, emb_mat):
        if bid in seen_ids:
            continue
        m = meta_by_id.get(bid)
        if not m:
            continue
        atype = m["asset_type"]
        if asset_type != "all" and atype != asset_type:
            continue
        seen_ids.add(bid)
        by_type_ids[atype].append(bid)
        by_type_vecs[atype].append(vec)

    groups_out: List[dict] = []
    types_to_scan = list(by_type_ids.keys())

    for t_idx, atype in enumerate(types_to_scan):
        ids_list = by_type_ids[atype]
        n = len(ids_list)
        if n < 2:
            continue
        V = np.vstack(by_type_vecs[atype])
        # Ensure unit L2 norm
        norms = np.linalg.norm(V, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        V = V / norms

        parent = list(range(n))

        def _find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def _union(a: int, b: int) -> None:
            ra, rb = _find(a), _find(b)
            if ra != rb:
                parent[rb] = ra

        node_best_sim: Dict[int, float] = defaultdict(float)
        group_max_sim: Dict[int, float] = defaultdict(float)

        chunk = 512
        for start in range(0, n, chunk):
            end = min(n, start + chunk)
            pct = 20.0 + ((t_idx + (end / n)) / max(1, len(types_to_scan))) * 70.0
            emit({"type": "progress", "percent": round(pct, 1), "message": f"Scanning {atype} visual similarity ({end}/{n})..."})

            sim = V[start:end] @ V.T
            # Only inspect upper triangle j > i
            rows, cols = np.where(sim >= threshold)
            for r_off, c in zip(rows.tolist(), cols.tolist()):
                i = start + r_off
                if c <= i:
                    continue
                sc = float(sim[r_off, c])
                _union(i, c)
                if sc > node_best_sim[i]:
                    node_best_sim[i] = sc
                if sc > node_best_sim[c]:
                    node_best_sim[c] = sc

        comps: Dict[int, List[int]] = defaultdict(list)
        for i in range(n):
            if i in node_best_sim:
                comps[_find(i)].append(i)

        for root_i, member_idxs in comps.items():
            if len(member_idxs) < 2:
                continue
            max_sim = max(node_best_sim[i] for i in member_idxs)
            items_payload = []
            for i in member_idxs[:12]:
                m = dict(meta_by_id[ids_list[i]])
                m["similarity_pct"] = round(min(100.0, node_best_sim[i] * 100.0), 1)
                items_payload.append(m)
            # Sort inside group: local first, then highest similarity / largest size
            items_payload.sort(key=lambda x: (0 if x["source"] == "local" else 1, -x["similarity_pct"], -float(x.get("file_size_mb") or 0)))
            groups_out.append({
                "asset_type": atype,
                "max_similarity_pct": round(min(100.0, max_sim * 100.0), 1),
                "items": items_payload,
            })

    groups_out.sort(key=lambda g: g["max_similarity_pct"], reverse=True)
    if max_groups > 0:
        groups_out = groups_out[:max_groups]

    emit({"type": "progress", "percent": 100, "message": f"Found {len(groups_out)} visual duplicate group(s)."})
    res = {
        "type": "visual_duplicates",
        "threshold": threshold,
        "asset_type": asset_type,
        "total_groups": len(groups_out),
        "total_items": sum(len(g["items"]) for g in groups_out),
        "groups": groups_out,
    }
    emit(res)
    return res


class EmbeddingsStore:
    """In-memory vector store loaded from clip_embeddings.npz for millisecond similarity ranking."""

    def __init__(self, npz_path: Path) -> None:
        self.npz_path = npz_path
        self.block_ids: List[str] = []
        self.embs_f32 = None
        self.num_blocks = 0

    def load(self) -> None:
        np = _import_numpy()

        if not self.npz_path.is_file():
            raise FileNotFoundError(
                f"AI visual index not built yet ({self.npz_path}). Run Rebuild / Update AI Visual Index first."
            )
        data = np.load(self.npz_path, allow_pickle=False)
        self.block_ids = [str(x) for x in data["block_ids"]]
        self.embs_f32 = data["embeddings"].astype(np.float32)
        self.num_blocks = len(set(self.block_ids))

    def rank(self, query_vec: "np.ndarray", mode: str, top_k: int) -> List[dict]:
        if self.embs_f32 is None or len(self.block_ids) == 0:
            return []
        scores = self.embs_f32 @ query_vec
        best_by_block: Dict[str, float] = {}
        for bid, sc in zip(self.block_ids, scores.tolist()):
            prev = best_by_block.get(bid)
            if prev is None or sc > prev:
                best_by_block[bid] = sc

        ranked = sorted(best_by_block.items(), key=lambda kv: kv[1], reverse=True)
        if top_k > 0:
            ranked = ranked[:top_k]

        out: List[dict] = []
        for bid, sc in ranked:
            if mode == "text":
                # CLIP ViT-B/32 text cosine similarity typically spans ~0.17..0.34
                pct = int(round(max(5.0, min(99.0, ((sc - 0.16) / 0.17) * 60.0 + 39.0))))
            else:
                # Image-to-image cosine similarity typically spans ~0.45..0.98
                pct = int(round(max(5.0, min(100.0, ((sc - 0.40) / 0.56) * 65.0 + 35.0))))
            out.append({"block_id": bid, "score": round(float(sc), 5), "percent": pct})
        return out


def run_search_text(engine: ClipEngine, store: EmbeddingsStore, query: str, top_k: int, req_id: Optional[str] = None) -> dict:
    t0 = time.perf_counter()
    vec = engine.encode_text(query)
    results = store.rank(vec, mode="text", top_k=top_k)
    res = {
        "type": "results",
        "mode": "text",
        "query": query,
        "top_k": top_k,
        "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        "results": results,
    }
    if req_id is not None:
        res["req_id"] = req_id
    return res


def run_search_image(engine: ClipEngine, store: EmbeddingsStore, image_path: Path, top_k: int, req_id: Optional[str] = None) -> dict:
    if not image_path.is_file():
        raise FileNotFoundError(f"Query image not found: {image_path}")
    t0 = time.perf_counter()
    vec = engine.encode_single_image(image_path)
    results = store.rank(vec, mode="image", top_k=top_k)
    res = {
        "type": "results",
        "mode": "image",
        "query": str(image_path),
        "top_k": top_k,
        "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        "results": results,
    }
    if req_id is not None:
        res["req_id"] = req_id
    return res


def run_daemon(engine: ClipEngine, embeddings_path: Path) -> int:
    """Keep CLIP model and embeddings loaded in RAM and serve JSON requests on stdin."""
    engine.load()
    if engine.is_cuda:
        try:
            engine.encode_text("warmup")
        except Exception:
            pass
    store = EmbeddingsStore(embeddings_path)
    if embeddings_path.is_file():
        store.load()
    emit(
        {
            "type": "ready",
            "device": engine.device,
            "model": MODEL_TAG,
            "indexed_blocks": store.num_blocks,
            "indexed_images": len(store.block_ids),
        }
    )

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as exc:
            emit({"type": "error", "message": f"Invalid JSON request: {exc}"})
            continue

        cmd = req.get("cmd", "")
        req_id = req.get("req_id")
        try:
            if cmd == "quit":
                emit({"type": "bye"})
                break
            if cmd == "ping":
                emit({"type": "pong", "req_id": req_id})
            elif cmd == "reload_index":
                store.load()
                emit({"type": "reloaded", "indexed_blocks": store.num_blocks, "indexed_images": len(store.block_ids), "req_id": req_id})
            elif cmd == "search_text":
                if store.embs_f32 is None:
                    store.load()
                emit(run_search_text(engine, store, str(req.get("query", "")), int(req.get("top_k", 60)), req_id=req_id))
            elif cmd == "search_image":
                if store.embs_f32 is None:
                    store.load()
                emit(run_search_image(engine, store, Path(str(req.get("image_path", ""))), int(req.get("top_k", 60)), req_id=req_id))
            else:
                emit({"type": "error", "message": f"Unknown command: {cmd}", "req_id": req_id})
        except Exception as exc:
            emit({"type": "error", "message": str(exc), "req_id": req_id})
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Offline CLIP visual, classification, duplicate & color worker.")
    p.add_argument("--library-root", default=str(DEFAULT_LIBRARY_ROOT), help="Root folder containing library_index.json")
    p.add_argument("--embeddings", default=str(DEFAULT_EMBEDDINGS_PATH), help="Path to clip_embeddings.npz")
    p.add_argument("--build-index", action="store_true", help="Build or incrementally update clip_embeddings.npz + color cache")
    p.add_argument("--extract-colors", action="store_true", help="Extract architectural color palette cache cleanly")
    p.add_argument("--auto-classify", action="store_true", help="Zero-shot CLIP auto-tagging & categorization")
    p.add_argument("--mode", choices=["tags_only", "tags_and_category"], default="tags_only", help="Auto-classify update mode")
    p.add_argument("--scope", choices=["ambiguous", "all"], default="ambiguous", help="Target scope for --auto-classify")
    p.add_argument("--asset-type", choices=["block", "material", "all"], default="block", help="Target asset type")
    p.add_argument("--min-confidence", type=float, default=0.23, help="Minimum cosine similarity confidence threshold")
    p.add_argument("--dry-run", action="store_true", help="Preview --auto-classify results without modifying files/indexes")
    p.add_argument("--find-visual-duplicates", action="store_true", help="Find visually duplicate groups via CLIP cosine similarity")
    p.add_argument("--threshold", type=float, default=0.96, help="Cosine similarity threshold for --find-visual-duplicates")
    p.add_argument("--rebuild", action="store_true", help="Force full re-encoding of all preview images")
    p.add_argument("--limit", type=int, default=0, help="Optional block limit (for quick tests)")
    p.add_argument("--search-text", default="", help="Semantic text query")
    p.add_argument("--search-image", default="", help="Reference image path for visual similarity search")
    p.add_argument("--top-k", type=int, default=60, help="Maximum ranked results to return")
    p.add_argument("--daemon", action="store_true", help="Keep model loaded and read JSON commands from stdin")
    p.add_argument("--download-model", action="store_true", help="Pre-download model weights into _ai_models")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    lib_root = Path(args.library_root)
    emb_path = Path(args.embeddings)

    # Pure Pillow/NumPy commands don't need PyTorch or OpenCLIP weights at all
    if args.extract_colors:
        try:
            extract_colors_index(
                library_root=lib_root,
                cache_path=COLOR_PALETTE_CACHE_PATH,
                limit_blocks=max(0, int(args.limit)),
                rebuild_all=bool(args.rebuild),
                emit_done=True,
            )
            return 0
        except MissingAIDependencyError as exc:
            emit({"type": "error", "code": "missing_ai_deps", "message": str(exc)})
            return 1
        except Exception as exc:
            emit({"type": "error", "message": str(exc)})
            return 1

    if args.find_visual_duplicates:
        try:
            run_find_visual_duplicates(
                library_root=lib_root,
                embeddings_path=emb_path,
                threshold=float(args.threshold),
                asset_type=str(args.asset_type),
            )
            return 0
        except MissingAIDependencyError as exc:
            emit({"type": "error", "code": "missing_ai_deps", "message": str(exc)})
            return 1
        except Exception as exc:
            emit({"type": "error", "message": str(exc)})
            return 1

    allow_net = bool(args.download_model or not (MODEL_CACHE_DIR / ".model_cached").is_file())
    engine = ClipEngine(allow_network=allow_net)

    try:
        if args.download_model:
            engine.load()
            emit({"type": "ready", "device": engine.device, "model": MODEL_TAG, "indexed_blocks": 0, "indexed_images": 0})
            return 0

        if args.build_index:
            res = build_index(
                engine=engine,
                library_root=lib_root,
                embeddings_path=emb_path,
                limit_blocks=max(0, int(args.limit)),
                rebuild_all=bool(args.rebuild),
            )
            emit(res)
            return 0

        if args.auto_classify:
            run_auto_classify(
                engine=engine,
                library_root=lib_root,
                embeddings_path=emb_path,
                mode=str(args.mode),
                scope=str(args.scope),
                asset_type=str(args.asset_type),
                min_confidence=float(args.min_confidence),
                limit_blocks=max(0, int(args.limit)),
                dry_run=bool(args.dry_run),
            )
            return 0

        if args.daemon:
            return run_daemon(engine, emb_path)

        if args.search_text:
            store = EmbeddingsStore(emb_path)
            store.load()
            emit(run_search_text(engine, store, args.search_text, args.top_k))
            return 0

        if args.search_image:
            store = EmbeddingsStore(emb_path)
            store.load()
            emit(run_search_image(engine, store, Path(args.search_image), args.top_k))
            return 0

        emit({"type": "error", "message": "Specify an AI command (--build-index, --extract-colors, --auto-classify, --find-visual-duplicates, --search-text, --search-image, --daemon)."})
        return 2
    except MissingAIDependencyError as exc:
        emit({"type": "error", "code": "missing_ai_deps", "message": str(exc)})
        return 1
    except Exception as exc:
        emit({"type": "error", "message": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
