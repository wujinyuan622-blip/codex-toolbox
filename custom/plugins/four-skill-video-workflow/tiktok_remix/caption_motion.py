import json
import html
import random
import unicodedata
from collections import Counter
from pathlib import Path

from .framework import schema_matches


CATALOG_PATH = Path(__file__).parents[1] / "skills" / "tiktok-smart-remixer" / "assets" / "caption-presets" / "catalog.json"
SCHEMA_PATH = Path(__file__).parents[1] / "schemas" / "caption-preset-catalog.schema.json"
WORD_TIMING_SCHEMA_PATH = Path(__file__).parents[1] / "schemas" / "word-timings.schema.json"
PRESET_IDS = ["word_focus", "stable_phrase_highlight", "full_sentence", "split_hook_body", "semantic_keyword"]
PRESET_NAMES_ZH = {
    "word_focus": "逐词聚焦",
    "stable_phrase_highlight": "稳定短句高亮",
    "full_sentence": "完整句稳读",
    "split_hook_body": "上下分层",
    "semantic_keyword": "语义关键词强化",
}
_BASE_SIZES = {
    "word_focus": 80, "stable_phrase_highlight": 66,
    "full_sentence": 58, "split_hook_body": 70,
    "semantic_keyword": 64,
}
_LAYOUT_OFFSETS = {"top_safe": 240, "lower_safe": 280}
_SPLIT_TOP_OFFSET = 120
_WORD_MARGIN_EM = {"x": .08, "y": .04}
_CHIP_PADDING_EM = {"x": .14, "y": .04}
_OUTLINE = {"stroke": 3, "shadow_y": 5, "blur": 12}
_SHADOW = {"y": 7, "blur": 15}
SENTENCE_END = frozenset(".!?;:。！？；：")
_FONT_STACKS = {
    "Arial": '"Avenir Next", sans-serif',
    "Arial Black": '"Avenir Next Condensed", sans-serif',
    "Noto Sans CJK SC": '"PingFang SC", sans-serif',
}


def _word_timing_schema() -> dict:
    return json.loads(WORD_TIMING_SCHEMA_PATH.read_text(encoding="utf-8"))


def _normalized_word(value: str) -> str:
    return "".join(
        character
        for character in unicodedata.normalize("NFKC", value).casefold()
        if character.isalnum()
    )


def _segment_tokens(text: str, words: list[dict]) -> list[tuple[str, str]]:
    text = unicodedata.normalize("NFKC", text)
    stream = [
        (character, index)
        for index, source in enumerate(text)
        for character in source.casefold()
        if character.isalnum()
    ]
    spans = []
    cursor = 0
    for word in words:
        normalized = _normalized_word(word["text"])
        end = cursor + len(normalized)
        if not normalized or "".join(item[0] for item in stream[cursor:end]) != normalized:
            raise ValueError("word order mismatch")
        spans.append((stream[cursor][1], stream[end - 1][1] + 1))
        cursor = end
    if cursor != len(stream):
        raise ValueError("word order mismatch")
    return [
        (
            text[start:end],
            "".join(
                character
                for character in text[end:spans[index + 1][0] if index + 1 < len(spans) else len(text)]
                if unicodedata.category(character).startswith("P")
            ),
        )
        for index, (start, end) in enumerate(spans)
    ]


def _validate_words_against_segments(words: list[dict], segments: list[dict]) -> None:
    try:
        expected = []
        cursor = 0
        for segment in segments:
            start = cursor
            while cursor < len(words) and words[cursor]["segment_id"] == segment["segment_id"]:
                cursor += 1
            segment_words = words[start:cursor]
            _segment_tokens(segment["text"], segment_words)
            expected.extend(
                (segment["segment_id"], word, segment["start_us"], segment["end_us"])
                for word in segment_words
            )
        if cursor != len(words):
            raise ValueError("word order mismatch")
    except (KeyError, TypeError):
        raise ValueError("invalid caption segments") from None
    if [word["word_index"] for word in words] != list(range(len(words))):
        raise ValueError("word indices are not continuous")
    if any(
        word["start_us"] >= word["end_us"]
        or (index and word["start_us"] < words[index - 1]["end_us"])
        for index, word in enumerate(words)
    ):
        raise ValueError("word timings are not monotonic")
    if any(
        word["segment_id"] != segment_id
        or word["start_us"] < start_us
        or word["end_us"] > end_us
        for word, (segment_id, _, start_us, end_us) in zip(words, expected)
    ):
        raise ValueError("word outside segment")


def load_formal_words(
    path: Path,
    timings: dict,
    *,
    expected_audio_sha256: str,
    expected_script_sha256: str,
) -> list[dict]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise ValueError("invalid formal word timings") from None
    if not isinstance(payload, dict):
        raise ValueError("invalid formal word timings")
    if payload.get("formal_export_allowed") is not True or payload.get("method") != "whisperx":
        raise ValueError("formal word timings required")
    if not schema_matches(payload, _word_timing_schema()):
        raise ValueError("invalid formal word timings")
    if payload["audio_sha256"] != expected_audio_sha256:
        raise ValueError("audio hash mismatch")
    if payload["script_sha256"] != expected_script_sha256:
        raise ValueError("script hash mismatch")
    _validate_words_against_segments(payload["words"], timings.get("segments"))
    return payload["words"]


def build_caption_groups(
    segments: list[dict], words: list[dict], preset_id: str,
) -> list[dict]:
    if preset_id not in PRESET_IDS:
        raise ValueError("unknown caption preset")
    _validate_words_against_segments(words, segments)
    by_segment = {segment["segment_id"]: [] for segment in segments}
    display = {}
    sentence_ends = {}
    for word in words:
        by_segment[word["segment_id"]].append(word)
    for segment in segments:
        segment_words = by_segment[segment["segment_id"]]
        tokens = _segment_tokens(segment["text"], segment_words)
        sentence_ends[segment["segment_id"]] = {
            index for index, (_, punctuation) in enumerate(tokens)
            if any(character in SENTENCE_END for character in punctuation)
        }
        for word, (text, punctuation) in zip(segment_words, tokens):
            display[word["word_index"]] = text + punctuation

    def chunks(
        segment_words: list[dict], maximum: int, sentence_ends: set[int],
    ) -> list[list[dict]]:
        result, current = [], []
        for index, word in enumerate(segment_words):
            current.append(word)
            if len(current) == maximum or (
                len(current) >= 2 and index in sentence_ends
            ):
                result.append(current)
                current = []
        if current:
            if len(current) == 1 and result:
                if len(result[-1]) == maximum:
                    current.insert(0, result[-1].pop())
                    result.append(current)
                else:
                    result[-1].extend(current)
            else:
                result.append(current)
        return result

    def group(segment: dict, group_words: list[dict]) -> dict:
        rendered_words = [
            {**word, "display_text": display[word["word_index"]]}
            for word in group_words
        ]
        midpoint = (len(rendered_words) + 1) // 2
        return {
            "text": " ".join(display[word["word_index"]] for word in group_words),
            "start_us": group_words[0]["start_us"],
            "end_us": group_words[-1]["end_us"],
            "segment_id": segment["segment_id"],
            "role": segment.get("role"),
            "words": rendered_words,
            "line_word_counts": (
                [len(rendered_words)] if len(rendered_words) <= 6
                else [midpoint, len(rendered_words) - midpoint]
            ),
        }

    if preset_id == "word_focus":
        return [
            dict(group(segment, [word]), active_word_index=word["word_index"])
            for segment in segments
            for word in by_segment[segment["segment_id"]]
        ]

    maximum = {
        "stable_phrase_highlight": 5,
        "full_sentence": 12,
        "split_hook_body": 8,
        "semantic_keyword": 6,
    }[preset_id]
    groups = [
        group(segment, group_words)
        for segment in segments
        for group_words in chunks(
            by_segment[segment["segment_id"]], maximum,
            sentence_ends[segment["segment_id"]],
        )
    ]
    if preset_id == "full_sentence":
        for item in groups:
            item["lines"] = [item["text"]]
            if len(item["words"]) > 6:
                midpoint = (len(item["words"]) + 1) // 2
                item["lines"] = [
                    " ".join(word["display_text"] for word in item["words"][:midpoint]),
                    " ".join(word["display_text"] for word in item["words"][midpoint:]),
                ]
            keyword = max(
                item["words"], key=lambda word: len(_normalized_word(word["text"])),
            )
            item["keyword_word_indices"] = [keyword["word_index"]]
    elif preset_id == "split_hook_body":
        for item in groups:
            item["placement"] = (
                "top_title" if (item["role"] or "").casefold() == "hook" else "body"
            )
    elif preset_id == "semantic_keyword":
        categories = {
            "hook": "hook", "pain": "problem", "problem": "problem",
            "risk": "problem", "product": "product", "demo": "product",
            "result": "result", "proof": "result", "offer": "offer", "cta": "cta",
        }
        for item in groups:
            item["semantic_category"] = categories.get(
                (item["role"] or "").casefold(), "general",
            )
            keyword = max(
                item["words"], key=lambda word: len(_normalized_word(word["text"])),
            )
            item["keyword_word_indices"] = [keyword["word_index"]]
    return groups


def _catalog_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def load_caption_catalog(path: Path = CATALOG_PATH) -> dict:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError
        presets = payload.get("presets", [])
        if not schema_matches(payload, _catalog_schema()):
            raise ValueError
        preset_ids = [preset["preset_id"] for preset in presets]
        if len(preset_ids) != len(set(preset_ids)) or preset_ids != PRESET_IDS:
            raise ValueError
        if any(not preset["fonts"] for preset in presets):
            raise ValueError
        if any(
            preset["size_scale"]["min"] < 0.92
            or preset["size_scale"]["max"] > 1.08
            or preset["size_scale"]["min"] > preset["size_scale"]["max"]
            for preset in presets
        ):
            raise ValueError
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        raise ValueError("invalid caption preset catalog") from None
    return payload


def _rank_presets(
    presets: list[dict], context: dict, usage: Counter,
) -> list[dict]:
    roles = set(context.get("roles", []))
    safe_layouts = set(context.get("safe_layouts", []))
    density = context.get("text_density", 0)
    required_lines = context.get("max_lines", 1)
    ranked = []
    for preset in presets:
        role_matches = len(roles.intersection(preset["roles"]))
        if roles and not role_matches:
            continue
        if safe_layouts and preset["layout_family"] not in safe_layouts:
            continue
        if preset["max_lines"] < required_lines:
            continue
        score = -100 * usage[preset["preset_id"]] + 10 * role_matches
        if isinstance(density, (int, float)) and not isinstance(density, bool):
            score -= abs(preset["max_words"] - density)
        ranked.append({
            **preset,
            "selection_score": score,
            "selection_reason": (
                f"role_matches={role_matches};usage={usage[preset['preset_id']]}"
            ),
        })
    return sorted(
        ranked, key=lambda item: (-item["selection_score"], item["preset_id"]),
    )


def _top_tied(ranked: list[dict]) -> list[dict]:
    if not ranked:
        return []
    top = ranked[0]["selection_score"]
    return [item for item in ranked if item["selection_score"] == top]


def _choose_allowed_parameters(
    variant_id: str, preset: dict, rng: random.Random,
) -> dict:
    palette_index = rng.randrange(len(preset["palettes"]))
    return {
        "variant_id": variant_id,
        "preset_id": preset["preset_id"],
        "font_id": rng.choice(preset["fonts"]),
        "palette_id": f"palette_{palette_index + 1:03d}",
        "edge_style": rng.choice(preset["edge_styles"]),
        "motion_family": preset["motion_family"],
        "layout_family": preset["layout_family"],
        "size_scale": round(rng.uniform(
            preset["size_scale"]["min"], preset["size_scale"]["max"],
        ), 3),
        "selection_reason": preset["selection_reason"],
    }


def plan_caption_assignments(
    variant_ids: list[str], catalog: dict, context: dict, seed: int,
) -> list[dict]:
    if (
        not isinstance(variant_ids, list) or not variant_ids
        or len(variant_ids) != len(set(variant_ids))
        or not all(isinstance(item, str) and item for item in variant_ids)
        or not isinstance(seed, int) or isinstance(seed, bool)
    ):
        raise ValueError("invalid caption assignment inputs")
    preset_ids = {preset["preset_id"] for preset in catalog["presets"]}
    allowed = context.get("allowed_preset_ids")
    if allowed is not None:
        if (
            not isinstance(allowed, list)
            or not all(isinstance(item, str) for item in allowed)
            or not set(allowed) <= preset_ids
        ):
            raise ValueError("unknown caption preset whitelist")
        presets = [
            preset for preset in catalog["presets"]
            if preset["preset_id"] in allowed
        ]
    else:
        presets = catalog["presets"]
    rng = random.Random(seed)
    usage = Counter()
    assignments = []
    for variant_id in variant_ids:
        tied = _top_tied(_rank_presets(presets, context, usage))
        if not tied:
            raise ValueError("no eligible caption preset")
        preset = rng.choice(tied)
        assignments.append(_choose_allowed_parameters(variant_id, preset, rng))
        usage[preset["preset_id"]] += 1
    return assignments


def _group_layout(group, layout):
    return (
        "top_title" if group.get("placement") == "top_title" else
        "body" if group.get("placement") == "body" else layout
    )


def _caption_top(layout, height, safe_area, box_height):
    if layout == "top_title":
        return safe_area["top"] + _SPLIT_TOP_OFFSET
    if layout == "top_safe":
        return safe_area["top"] + _LAYOUT_OFFSETS["top_safe"]
    if layout == "center_safe":
        return round(height * .46)
    return height - safe_area["bottom"] - _LAYOUT_OFFSETS["lower_safe"] - box_height


def _glyph_em_width(text):
    width = 0.0
    for character in text:
        category = unicodedata.category(character)
        if category.startswith("M"):
            continue
        if character.isspace():
            width += .33
        elif unicodedata.east_asian_width(character) in {"W", "F", "A"}:
            width += 1.0
        elif character in "WM@#%&mw":
            width += .95
        elif character.isupper():
            width += .75
        elif category.startswith("P"):
            width += .55
        else:
            width += .65
    return width


def _edge_expansion(edge_style):
    if edge_style == "outline":
        return _OUTLINE["stroke"] + _OUTLINE["blur"], _OUTLINE["stroke"] + _OUTLINE["blur"] + abs(_OUTLINE["shadow_y"])
    if edge_style == "shadow":
        return _SHADOW["blur"], _SHADOW["blur"] + abs(_SHADOW["y"])
    return 0, 0


def _boxes_for_layout(groups, assignment, layout, scale, canvas, safe_area):
    boxes = []
    preset_id = assignment["preset_id"]
    edge_x, edge_y = _edge_expansion(assignment["edge_style"])
    for group in groups:
        counts = group.get("line_word_counts", [len(group.get("words", []))])
        if not counts or len(counts) > 2:
            return None
        words, cursor, widths, heights = group.get("words", []), 0, [], []
        keyword_indices = set(group.get("keyword_word_indices", []))
        rendered_size = _BASE_SIZES[preset_id] * scale
        for count in counts:
            line_words = words[cursor:cursor + count]
            cursor += count
            chips = sum(
                preset_id == "stable_phrase_highlight"
                or word.get("word_index") in keyword_indices
                for word in line_words
            )
            widths.append(
                sum(_glyph_em_width(str(word.get("display_text", word.get("text", "")))) for word in line_words) * rendered_size
                + max(0, len(line_words) - 1) * .33 * rendered_size
                + len(line_words) * 2 * _WORD_MARGIN_EM["x"] * rendered_size
                + chips * 2 * _CHIP_PADDING_EM["x"] * rendered_size
                + 2 * edge_x
            )
            heights.append(
                rendered_size * 1.08
                + 2 * _WORD_MARGIN_EM["y"] * rendered_size
                + (2 * _CHIP_PADDING_EM["y"] * rendered_size if chips else 0)
            )
        width = max(widths, default=0)
        height = sum(heights) + 2 * edge_y
        effective_layout = _group_layout(group, layout)
        if effective_layout == "body":
            effective_layout = "lower_safe"
        y = _caption_top(effective_layout, canvas["height"], safe_area, height)
        boxes.append({
            "x": (canvas["width"] - width) / 2, "y": y,
            "width": width, "height": height,
            "start_us": group.get("start_us", 0), "end_us": group.get("end_us", 0),
        })
    return boxes


def _rectangles_overlap(first, second):
    if (
        second.get("start_us") is not None and second.get("end_us") is not None
        and (first["end_us"] <= second["start_us"] or first["start_us"] >= second["end_us"])
    ):
        return False
    return not (
        first["x"] + first["width"] <= second["x"]
        or second["x"] + second["width"] <= first["x"]
        or first["y"] + first["height"] <= second["y"]
        or second["y"] + second["height"] <= first["y"]
    )


def check_caption_safety(
    groups: list[dict], assignment: dict, canvas: dict, safe_area: dict,
    occupied_regions: list[dict],
) -> dict:
    """Return bounded layout advice; absent person/product evidence stays manual."""
    issues, steps = [], []
    valid_geometry = (
        isinstance(groups, list) and bool(groups)
        and isinstance(assignment, dict)
        and assignment.get("preset_id") in PRESET_IDS
        and assignment.get("layout_family") in {"top_safe", "center_safe", "lower_safe"}
        and isinstance(canvas, dict) and set(canvas) == {"width", "height"}
        and all(isinstance(value, int) and not isinstance(value, bool) and value > 0 for value in canvas.values())
        and isinstance(safe_area, dict) and set(safe_area) == {"top", "right", "bottom", "left"}
        and all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in safe_area.values())
        and canvas["width"] > safe_area["left"] + safe_area["right"]
        and canvas["height"] > safe_area["top"] + safe_area["bottom"]
        and isinstance(occupied_regions, list)
    )
    if not valid_geometry:
        return {
            "status": "failed", "sync_status": "failed", "size_status": "failed",
            "safe_area_status": "failed", "selected_layout": None,
            "size_scale": assignment.get("size_scale") if isinstance(assignment, dict) else None,
            "recommended_layout": None, "recommended_size_scale": None,
            "issues": ["invalid_safety_inputs"], "resolution_steps": ["fail_no_safe_position"],
        }

    scale = assignment.get("size_scale")
    size_ok = isinstance(scale, (int, float)) and not isinstance(scale, bool) and .92 <= scale <= 1.08
    if not size_ok:
        issues.append("size_scale_out_of_range")
    lines_ok = all(
        isinstance(group, dict) and isinstance(group.get("words"), list)
        and isinstance(group.get("line_word_counts", [len(group["words"])]), list)
        and 1 <= len(group.get("line_word_counts", [len(group["words"])])) <= 2
        and all(isinstance(count, int) and not isinstance(count, bool) and count > 0
                for count in group.get("line_word_counts", [len(group["words"])]))
        and sum(group.get("line_word_counts", [len(group["words"])])) == len(group["words"])
        for group in groups
    )
    if not lines_ok:
        issues.append("invalid_line_word_counts")
        if any(
            isinstance(group, dict)
            and isinstance(group.get("line_word_counts"), list)
            and len(group["line_word_counts"]) > 2
            for group in groups
        ):
            issues.append("more_than_two_lines")
    sync_ok = all(
        isinstance(group, dict)
        and isinstance(group.get("start_us"), int)
        and isinstance(group.get("end_us"), int)
        and group["start_us"] < group["end_us"]
        and bool(group.get("words"))
        and all(
            isinstance(word, dict)
            and isinstance(word.get("start_us"), int)
            and isinstance(word.get("end_us"), int)
            and word["start_us"] < word["end_us"]
            for word in group["words"]
        )
        for group in groups
    )
    if not sync_ok:
        issues.append("missing_word_time")

    regions, invalid_region = [], False
    for region in occupied_regions:
        if (
            not isinstance(region, dict) or region.get("kind") not in {"person", "product", "packaging"}
            or not all(isinstance(region.get(key), (int, float)) and not isinstance(region.get(key), bool) for key in ("x", "y", "width", "height"))
            or region["width"] <= 0 or region["height"] <= 0
            or (("start_us" in region or "end_us" in region) and not (
                isinstance(region.get("start_us"), int)
                and isinstance(region.get("end_us"), int)
                and region["start_us"] < region["end_us"]
            ))
        ):
            invalid_region = True
        else:
            regions.append(region)
    if invalid_region:
        issues.append("invalid_occupied_region")
    missing = sorted({"person", "product"} - {region["kind"] for region in regions})
    if missing:
        issues.append("missing_occupied_regions:" + ",".join(missing))

    selected_layout = assignment.get("layout_family") if size_ok else None
    selected_scale = scale if size_ok else None
    recommended_layout = recommended_scale = None
    saw_collision = saw_overflow = False
    if size_ok and lines_ok and sync_ok and not invalid_region:
        layouts = [assignment.get("layout_family")] + [
            value for value in ("top_safe", "center_safe", "lower_safe")
            if value != assignment.get("layout_family")
        ]
        scales = [float(scale)] + ([] if float(scale) == .92 else [.92])
        safe_bounds = {
            "x": safe_area["left"], "y": safe_area["top"],
            "width": canvas["width"] - safe_area["left"] - safe_area["right"],
            "height": canvas["height"] - safe_area["top"] - safe_area["bottom"],
        }
        current_boxes = _boxes_for_layout(
            groups, assignment, assignment["layout_family"],
            float(scale), canvas, safe_area,
        )
        current_overflow = any(not (
            box["x"] >= safe_bounds["x"] and box["y"] >= safe_bounds["y"]
            and box["x"] + box["width"] <= safe_bounds["x"] + safe_bounds["width"]
            and box["y"] + box["height"] <= safe_bounds["y"] + safe_bounds["height"]
        ) for box in current_boxes)
        current_collision = any(
            _rectangles_overlap(box, region)
            for box in current_boxes for region in regions
        )
        saw_overflow, saw_collision = current_overflow, current_collision
        for candidate_scale in scales:
            if candidate_scale != float(scale):
                steps.append(f"try_size_scale:{candidate_scale:.2f}")
            for layout in layouts:
                steps.append(f"try_layout:{layout}")
                boxes = _boxes_for_layout(
                    groups, assignment, layout, candidate_scale,
                    canvas, safe_area,
                )
                if boxes is None or any(not (
                    box["x"] >= safe_bounds["x"] and box["y"] >= safe_bounds["y"]
                    and box["x"] + box["width"] <= safe_bounds["x"] + safe_bounds["width"]
                    and box["y"] + box["height"] <= safe_bounds["y"] + safe_bounds["height"]
                ) for box in boxes):
                    continue
                if any(_rectangles_overlap(box, region) for box in boxes for region in regions):
                    continue
                recommended_layout, recommended_scale = layout, candidate_scale
                break
            if recommended_layout is not None:
                break
    if saw_collision:
        issues.append("occupied_collision")
    if saw_overflow:
        issues.append("safe_area_overflow")
    current_safe = size_ok and lines_ok and sync_ok and not invalid_region and not saw_collision and not saw_overflow
    if not current_safe and recommended_layout is None:
        steps.extend(["suggest_remove_decoration", "fail_no_safe_position"])
        issues.append("no_safe_position")

    invalid = not (size_ok and lines_ok and sync_ok) or invalid_region
    status = (
        "failed" if invalid
        else "failed" if not current_safe and recommended_layout is None
        else "adjustment_required" if not current_safe
        else "manual_review_required" if missing
        else "passed"
    )
    return {
        "status": status,
        "sync_status": "passed" if sync_ok else "failed",
        "size_status": "passed" if size_ok and lines_ok else "failed",
        "safe_area_status": (
            "failed" if status == "failed" else
            "adjustment_required" if status == "adjustment_required" else
            "manual_review_required" if missing else "passed"
        ),
        "selected_layout": selected_layout, "size_scale": selected_scale,
        "recommended_layout": recommended_layout if status == "adjustment_required" else None,
        "recommended_size_scale": recommended_scale if status == "adjustment_required" else None,
        "issues": issues, "resolution_steps": steps,
    }


def render_caption_layer(
    groups: list[dict], assignment: dict, canvas: dict, safe_area: dict,
) -> tuple[str, list[str], list[int]]:
    """Render one closed caption preset; callers own the surrounding layer."""
    catalog = load_caption_catalog()
    preset = next((
        item for item in catalog["presets"]
        if item["preset_id"] == assignment.get("preset_id")
    ), None)
    if (
        preset is None
        or assignment.get("font_id") not in preset["fonts"]
        or assignment.get("motion_family") != preset["motion_family"]
        or assignment.get("layout_family") != preset["layout_family"]
        or assignment.get("edge_style") not in preset["edge_styles"]
        or not isinstance(assignment.get("size_scale"), (int, float))
        or isinstance(assignment.get("size_scale"), bool)
        or not preset["size_scale"]["min"] <= assignment["size_scale"] <= preset["size_scale"]["max"]
        or assignment["size_scale"] < .92 or assignment["size_scale"] > 1.08
        or not isinstance(canvas, dict) or not isinstance(safe_area, dict)
    ):
        raise ValueError("invalid caption assignment")

    preset_id = preset["preset_id"]
    font_stack = _FONT_STACKS[assignment["font_id"]]
    try:
        palette_index = int(assignment["palette_id"].split("_")[-1]) - 1
        palette = preset["palettes"][palette_index]
        if palette_index < 0:
            raise IndexError
        if set(safe_area) != {"top", "right", "bottom", "left"} or not all(
            isinstance(value, int) and not isinstance(value, bool) and value >= 0
            for value in safe_area.values()
        ):
            raise ValueError
    except (AttributeError, IndexError, TypeError, ValueError):
        raise ValueError("invalid caption assignment") from None
    base_size = _BASE_SIZES[preset_id]
    primary_font = font_stack.split(",", 1)[0]
    fit_width = max(320, canvas["width"] - safe_area["left"] - safe_area["right"] - 160)
    css = (
        f'<style>@font-face{{font-family:{primary_font};src:local({primary_font});font-style:normal;font-weight:100 900}}'
        f'.caption-preset-{preset_id}{{--caption-scale:{assignment["size_scale"]};'
        f'--fill:{palette["fill"]};--outline:{palette["outline"]};--accent:{palette["accent"]};'
        f'font-family:{font_stack};font-size:calc({base_size}px * var(--caption-scale));'
        'line-height:1.08;font-weight:900;text-align:center;text-wrap:balance;}'
        '.caption-group{opacity:0;visibility:hidden;position:absolute;left:'
        f'{safe_area["left"]}px;right:{safe_area["right"]}px;overflow:visible;color:var(--fill)}}'
        '.caption-layout-lower_safe{bottom:' + str(safe_area["bottom"] + _LAYOUT_OFFSETS["lower_safe"]) + 'px}'
        '.caption-layout-center_safe{top:' + str(round(canvas["height"] * .46)) + 'px;bottom:auto}'
        '.caption-layout-top_safe{top:' + str(safe_area["top"] + _LAYOUT_OFFSETS["top_safe"]) + 'px;bottom:auto}'
        f'.caption-edge-outline{{-webkit-text-stroke:{_OUTLINE["stroke"]}px var(--outline);text-shadow:0 {_OUTLINE["shadow_y"]}px {_OUTLINE["blur"]}px rgba(0,0,0,.34)}}'
        f'.caption-edge-shadow{{text-shadow:0 {_SHADOW["y"]}px {_SHADOW["blur"]}px var(--outline)}}'
        '.caption-edge-underline{text-decoration:underline;text-decoration-color:var(--accent);text-decoration-thickness:.12em;text-underline-offset:.12em}'
        '.caption-line{display:block;white-space:nowrap;max-width:98%}'
        f'.caption-word{{display:inline-block;margin:{_WORD_MARGIN_EM["y"]}em {_WORD_MARGIN_EM["x"]}em;transform-origin:50% 70%}}'
        f'.caption-chip{{display:inline-block;padding:{_CHIP_PADDING_EM["y"]}em {_CHIP_PADDING_EM["x"]}em;border-radius:.24em}}'
        '.caption-keyword-soft{color:var(--accent);transform:scale(1.02)}'
        '.caption-zone-top{top:' + str(safe_area["top"] + _SPLIT_TOP_OFFSET) + 'px;bottom:auto}'
        '.caption-zone-body{top:auto;bottom:' + str(safe_area["bottom"] + _LAYOUT_OFFSETS["lower_safe"]) + 'px}'
        '</style>'
    )
    elements, calls, keyframes = [], [], []
    for group_index, group in enumerate(groups):
        element_id = f"caption_{group_index + 1:03d}"
        placement = group.get("placement")
        zone = (
            " caption-zone-top" if placement == "top_title" else
            " caption-zone-body" if placement == "body" else ""
        )
        words = []
        keyword_indices = set(group.get("keyword_word_indices", []))
        for word in group["words"]:
            classes = "caption-word"
            if (
                preset_id == "stable_phrase_highlight"
                or word["word_index"] in keyword_indices
            ):
                classes += " caption-chip"
            if preset_id == "full_sentence" and word["word_index"] in keyword_indices:
                classes += " caption-keyword-soft"
            words.append(
                f'<span class="{classes}" data-word-index="{word["word_index"]}">'
                f'{html.escape(str(word.get("display_text", word["text"])))}</span>'
            )
        lines, cursor = [], 0
        for count in group.get("line_word_counts", [len(words)])[:2]:
            lines.append(f'<span class="caption-line">{" ".join(words[cursor:cursor + count])}</span>')
            cursor += count
        semantic_category = group.get("semantic_category", "general")
        elements.append(
            f'<div id="{element_id}" class="caption-group caption-preset-{preset_id} '
            f'caption-layout-{assignment["layout_family"]} caption-edge-{assignment["edge_style"]} '
            f'semantic-category-{semantic_category}{zone}" data-preset="{preset_id}" '
            f'data-max-lines="2">{"".join(lines)}</div>'
        )
        start, end = group["start_us"] / 1_000_000, group["end_us"] / 1_000_000
        group_duration = end - start
        lead = min(.1, group_duration / 3)
        entrance_duration = min(.24, group_duration / 3)
        exit_duration = min(.12, group_duration / 3)
        entrance_at = start + lead
        exit_at = end - exit_duration
        entrance_duration = min(entrance_duration, max(.005, exit_at - entrance_at - .005))
        entrance = {"word_focus": ("scale: 0.72", "back.out(1.7)"),
                    "stable_phrase_highlight": ("y: 26", "expo.out"),
                    "full_sentence": ("opacity: 0", "sine.out"),
                    "split_hook_body": ("x: -46", "power3.out"),
                    "semantic_keyword": ("scale: 0.9", "back.out(1.3)")}[preset_id]
        calls.extend([
            f'document.querySelectorAll("#{element_id} .caption-line").forEach(function(line){{'
            f'const fit=window.__hyperframes&&window.__hyperframes.fitTextFontSize;if(fit){{'
            f'const result=fit(line.textContent,{{maxWidth:{fit_width},'
            f'baseFontSize:{round(base_size * assignment["size_scale"])},minFontSize:42,'
            f'fontFamily:{json.dumps(font_stack)},fontWeight:900}});line.style.fontSize=result.fontSize+"px";}}}});',
            f'tl.fromTo("#{element_id}", {{ opacity: 0, visibility: "hidden", {entrance[0]} }}, '
            f'{{ opacity: 1, visibility: "visible", x: 0, y: 0, scale: 1, duration: {entrance_duration:.3f}, ease: "{entrance[1]}" }}, {entrance_at:.3f});',
        ])
        if preset_id in {"stable_phrase_highlight", "semantic_keyword", "word_focus"}:
            animated_words = (
                group["words"] if preset_id != "semantic_keyword" else
                [word for word in group["words"] if word["word_index"] in keyword_indices]
            )
            for word in animated_words:
                word_start = max(
                    entrance_at,
                    min(word["start_us"] / 1_000_000, exit_at - .01),
                )
                active_window = max(.005, exit_at - word_start)
                active_duration = min(.12, active_window * .55)
                scale = 1.08 if preset_id == "word_focus" else 1.04
                active_color = {
                    "product": palette["fill"],
                    "result": palette["outline"],
                }.get(group.get("semantic_category"), palette["accent"])
                calls.append(
                    f'tl.to("#{element_id} [data-word-index=\\"{word["word_index"]}\\"]", '
                    f'{{ color: "{active_color}", scale: {scale}, duration: {active_duration:.3f}, ease: "power2.out" }}, {word_start:.3f});'
                )
                if preset_id in {"stable_phrase_highlight", "semantic_keyword"}:
                    reset_at = word_start + active_duration + .001
                    reset_duration = min(.08, max(.005, exit_at - reset_at))
                    calls.append(
                        f'tl.to("#{element_id} [data-word-index=\\"{word["word_index"]}\\"]", '
                        f'{{ color: "{palette["fill"]}", scale: 1, duration: {reset_duration:.3f}, ease: "power1.in" }}, '
                        f'{reset_at:.3f});'
                    )
        calls.extend([
            f'tl.to("#{element_id}", {{ opacity: 0, scale: 0.96, duration: {exit_duration:.3f}, ease: "power2.in" }}, {exit_at:.3f});',
            f'tl.set("#{element_id}", {{ opacity: 0, visibility: "hidden" }}, {end:.3f});',
        ])
        keyframes.extend([round((start + .1) * 1000), round(end * 1000)])
    return css + "".join(elements), calls, sorted(set(keyframes))
