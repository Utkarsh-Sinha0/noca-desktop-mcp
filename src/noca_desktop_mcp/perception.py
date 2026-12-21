"""3-Stage Perception Engine:
- Stage 1: Compact Semantic IR + Stable Ref-Anchored Box IDs + Stateful Delta-Diff (0 image tokens)
- Stage 2: Local Zero-Bloat OCR Box Registration (Windows.Media.Ocr / Tesseract, 0 image tokens)
- Stage 3: Ultra-Fast Window-Cropped / Quadrant-Zoomed SoM + Downscale-First Password Blur + Blake2b Frame Dedup
"""

from __future__ import annotations

import base64
import hashlib
import io
from dataclasses import dataclass
from typing import Any

from .config import PerceptionConfig, SecurityConfig
from .ocr import OcrBox
from .security import SecurityBoundary

try:
    from PIL import Image, ImageDraw, ImageFilter

    HAS_PIL = True
except ImportError:
    HAS_PIL = False


@dataclass
class PerceptionResult:
    compact_text: str
    is_diff: bool
    node_count: int
    tree_hash: str
    box_map: dict[int, dict[str, Any]]
    redacted_types: list[str]


class SemanticPerceptionEngine:
    """Compiles NOCA accessibility trees into stable compact DSL + stateful diffs & fast SoM visuals."""

    def __init__(self, security: SecurityBoundary) -> None:
        self._security = security
        self._prev_lines: dict[str, list[str]] = {}
        self._prev_hashes: dict[str, str] = {}
        self._box_maps: dict[str, dict[int, dict[str, Any]]] = {}
        self._last_img_hashes: dict[str, str] = {}
        # Stable Ref-Anchored Box IDs: inserting new UI nodes never shifts existing box_ids!
        self._ref_to_box_id: dict[str, dict[str, int]] = {}
        self._next_box_id: dict[str, int] = {}

    def _alloc_box_id(self, window_id: str, ref: str) -> int:
        ref_map = self._ref_to_box_id.setdefault(window_id, {})
        if ref and ref in ref_map:
            return ref_map[ref]
        nxt = self._next_box_id.get(window_id, 0) + 1
        # Keep semantic IDs below 1000 so OCR IDs (>= 1000) never collide; wrap cleanly if huge
        if nxt == 1000:
            nxt = 2000
        self._next_box_id[window_id] = nxt
        if ref:
            ref_map[ref] = nxt
        return nxt

    def compile_tree(
        self,
        *,
        window_id: str,
        nodes: list[dict[str, Any]],
        p_cfg: PerceptionConfig,
        s_cfg: SecurityConfig,
        force_full: bool = False,
    ) -> PerceptionResult:
        lines: list[str] = []
        box_map: dict[int, dict[str, Any]] = {}
        redacted_all: list[str] = []

        for node in nodes:
            if len(lines) >= p_cfg.tree_max_nodes:
                lines.append(f"... [truncated at {p_cfg.tree_max_nodes} nodes]")
                break
            depth = int(node.get("depth", 0))
            if depth > p_cfg.tree_max_depth:
                continue

            role = str(node.get("role", "unknown"))
            name = str(node.get("name", "") or "")
            value = node.get("value")
            actions = node.get("actions") or []
            protected = bool(node.get("protected", False))
            ref = str(node.get("ref", ""))
            bounds = node.get("bounds")

            if (
                not name
                and value is None
                and role.lower() in {"pane", "group", "custom", "container"}
            ):
                continue

            box_idx = self._alloc_box_id(window_id, ref)
            if protected:
                safe_val = "[PROTECTED]"
            elif value is not None:
                safe_val, rtypes = self._security.redact_text(str(value), s_cfg)
                redacted_all.extend(rtypes)
            else:
                safe_val = None

            safe_name, rtypes_n = self._security.redact_text(name, s_cfg)
            redacted_all.extend(rtypes_n)

            indent = "  " * min(depth, 6)
            act_str = f" acts={','.join(actions)}" if actions else ""
            val_str = f' val="{safe_val}"' if safe_val is not None else ""
            ref_str = f" ref={ref}" if ref else ""
            line = (
                f'{indent}[{box_idx}] {role} "{safe_name}"{val_str}{act_str}{ref_str}'
            )
            lines.append(line)

            box_map[box_idx] = {
                "box_id": box_idx,
                "ref": ref,
                "role": role,
                "name": safe_name,
                "actions": actions,
                "protected": protected,
                "bounds": bounds,
            }

        full_text = "\n".join(lines)
        tree_hash = hashlib.blake2b(
            full_text.encode("utf-8"), digest_size=8
        ).hexdigest()
        self._box_maps[window_id] = box_map

        is_diff = False
        output_text = full_text
        if (
            p_cfg.delta_diff_enabled
            and not force_full
            and window_id in self._prev_lines
        ):
            prev = self._prev_lines[window_id]
            if prev == lines:
                output_text = "[NO_UI_CHANGE]"
                is_diff = True
            else:
                prev_set = set(prev)
                curr_set = set(lines)
                removed = [f"- {l}" for l in prev if l not in curr_set]
                added = [f"+ {l}" for l in lines if l not in prev_set]
                if len(removed) + len(added) < len(lines):
                    output_text = "\n".join(removed + added)
                    is_diff = True

        self._prev_lines[window_id] = lines
        self._prev_hashes[window_id] = tree_hash

        return PerceptionResult(
            compact_text=output_text,
            is_diff=is_diff,
            node_count=min(len(lines), p_cfg.tree_max_nodes),
            tree_hash=tree_hash,
            box_map=box_map,
            redacted_types=sorted(set(redacted_all)),
        )

    def register_ocr_boxes(
        self, window_id: str, boxes: list[OcrBox], s_cfg: SecurityConfig
    ) -> list[dict[str, Any]]:
        bmap = self._box_maps.setdefault(window_id, {})
        out: list[dict[str, Any]] = []
        for b in boxes:
            safe_text, _ = self._security.redact_text(b.text, s_cfg)
            entry = {
                "box_id": b.box_id,
                "ref": "",
                "role": "ocr_text",
                "name": safe_text,
                "confidence": b.confidence,
                "actions": ["click"],
                "protected": False,
                "bounds": b.bounds,
            }
            bmap[b.box_id] = entry
            out.append(entry)
        return out

    def get_box_map(self, window_id: str) -> dict[int, dict[str, Any]]:
        return self._box_maps.get(window_id, {})

    def resolve_box(self, window_id: str, box_id: int) -> dict[str, Any] | None:
        return self._box_maps.get(window_id, {}).get(box_id)

    def last_hash(self, window_id: str) -> str | None:
        return self._prev_hashes.get(window_id)

    def process_screenshot(
        self,
        *,
        raw_bytes: bytes,
        window_id: str,
        p_cfg: PerceptionConfig,
        s_cfg: SecurityConfig,
        protected_boxes: list[dict[str, int]] | None = None,
        quadrant: str | None = None,
        crop: list[int] | None = None,
        force: bool = False,
    ) -> tuple[str | None, str, dict[str, Any]]:
        """Ultra-fast crop/downscale-first SoM + password blur + Blake2b unchanged-frame deduplication."""
        img_hash = hashlib.blake2b(
            raw_bytes + str(quadrant).encode() + str(crop).encode(), digest_size=8
        ).hexdigest()
        if not force and raw_bytes and self._last_img_hashes.get(window_id) == img_hash:
            return (
                None,
                "image/none",
                {
                    "processed": True,
                    "unchanged": True,
                    "image_hash": img_hash,
                    "bytes": 0,
                },
            )
        self._last_img_hashes[window_id] = img_hash

        if not HAS_PIL or not raw_bytes:
            return (
                base64.b64encode(raw_bytes).decode("ascii"),
                "image/png",
                {"processed": False, "unchanged": False, "image_hash": img_hash},
            )

        img = Image.open(io.BytesIO(raw_bytes))
        if img.mode != "RGB":
            img = img.convert("RGB")
        orig_w, orig_h = img.size

        # 1. Crop / Quadrant zoom FIRST so we process 4x fewer pixels
        crop_offset_x, crop_offset_y = 0, 0
        if crop and len(crop) == 4:
            cx, cy, cw, ch = [int(v) for v in crop]
            x1, y1 = max(0, cx), max(0, cy)
            x2, y2 = min(orig_w, cx + cw), min(orig_h, cy + ch)
            if x2 > x1 and y2 > y1:
                img = img.crop((x1, y1, x2, y2))
                crop_offset_x, crop_offset_y = x1, y1
        elif quadrant in {"tl", "tr", "bl", "br", "center"}:
            hw, hh = orig_w // 2, orig_h // 2
            qmap = {
                "tl": (0, 0, hw, hh),
                "tr": (hw, 0, orig_w, hh),
                "bl": (0, hh, hw, orig_h),
                "br": (hw, hh, orig_w, orig_h),
                "center": (
                    orig_w // 4,
                    orig_h // 4,
                    (3 * orig_w) // 4,
                    (3 * orig_h) // 4,
                ),
            }
            x1, y1, x2, y2 = qmap[quadrant]
            img = img.crop((x1, y1, x2, y2))
            crop_offset_x, crop_offset_y = x1, y1

        # 2. Downscale BEFORE blur using fast BILINEAR (3x-5x faster than LANCZOS on 2K/4K frames)
        cur_w, cur_h = img.size
        scale = 1.0
        max_edge = max(cur_w, cur_h)
        if p_cfg.screenshot_max_edge_px > 0 and max_edge > p_cfg.screenshot_max_edge_px:
            scale = p_cfg.screenshot_max_edge_px / float(max_edge)
            img = img.resize(
                (max(1, int(cur_w * scale)), max(1, int(cur_h * scale))),
                Image.Resampling.BILINEAR,
            )

        out_w, out_h = img.size

        # 3. Fast BoxBlur on protected/password regions in downscaled coordinates
        if s_cfg.screenshot_password_blur:
            boxes_to_blur = list(protected_boxes or [])
            for b in self._box_maps.get(window_id, {}).values():
                if b.get("protected") and isinstance(b.get("bounds"), dict):
                    boxes_to_blur.append(b["bounds"])
            for box in boxes_to_blur:
                bx = int((box.get("x", 0) - crop_offset_x) * scale)
                by = int((box.get("y", 0) - crop_offset_y) * scale)
                bw = int(box.get("w", 0) * scale)
                bh = int(box.get("h", 0) * scale)
                rx1, ry1 = max(0, bx), max(0, by)
                rx2, ry2 = min(out_w, bx + bw), min(out_h, by + bh)
                if rx2 > rx1 and ry2 > ry1:
                    region = img.crop((rx1, ry1, rx2, ry2)).filter(
                        ImageFilter.BoxBlur(radius=8)
                    )
                    img.paste(region, (rx1, ry1))

        # 4. Draw Set-of-Mark (SoM) numbered bounding boxes
        som_count = 0
        if p_cfg.som_overlay_enabled:
            draw = ImageDraw.Draw(img)
            for bid, entry in self._box_maps.get(window_id, {}).items():
                bounds = entry.get("bounds")
                if not isinstance(bounds, dict):
                    continue
                x = int((bounds.get("x", 0) - crop_offset_x) * scale)
                y = int((bounds.get("y", 0) - crop_offset_y) * scale)
                w = int(bounds.get("w", 0) * scale)
                h = int(bounds.get("h", 0) * scale)
                if w <= 2 or h <= 2 or x + w < 0 or y + h < 0 or x > out_w or y > out_h:
                    continue
                draw.rectangle([x, y, x + w, y + h], outline=(220, 38, 38), width=2)
                draw.rectangle([x, max(0, y - 14), x + 28, y], fill=(220, 38, 38))
                draw.text((x + 3, max(0, y - 13)), str(bid), fill=(255, 255, 255))
                som_count += 1

        buf = io.BytesIO()
        fmt = p_cfg.screenshot_format.lower()
        if fmt == "png":
            # compress_level=1 is ~6x faster than optimize=True for live agent frames
            img.save(buf, format="PNG", compress_level=1)
            mime = "image/png"
        elif fmt == "webp":
            img.save(buf, format="WEBP", quality=p_cfg.screenshot_quality, method=0)
            mime = "image/webp"
        else:
            img.save(
                buf, format="JPEG", quality=p_cfg.screenshot_quality, subsampling=2
            )
            mime = "image/jpeg"

        raw_out = buf.getvalue()
        return (
            base64.b64encode(raw_out).decode("ascii"),
            mime,
            {
                "processed": True,
                "unchanged": False,
                "image_hash": img_hash,
                "orig_size": [orig_w, orig_h],
                "crop_offset": [crop_offset_x, crop_offset_y],
                "sent_size": [out_w, out_h],
                "scale": round(scale, 4),
                "som_boxes_drawn": som_count,
                "bytes": len(raw_out),
            },
        )


PerceptionEngine = SemanticPerceptionEngine
