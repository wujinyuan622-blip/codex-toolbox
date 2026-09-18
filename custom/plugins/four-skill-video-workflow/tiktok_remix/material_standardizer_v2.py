"""Skill 1 v2: separate product identity, purpose, risk, and adoption.

This module is deliberately deterministic. Visual-model evidence can be passed
in through the context, while folder names remain only fallback evidence.
"""
from __future__ import annotations

from typing import Any


IDENTITY_STATES = {"target", "other", "none", "ambiguous"}
ADOPTION_STATES = {"eligible", "eligible_with_risk", "manual_only", "ineligible"}
ASSET_CATEGORIES = {
    "pain_problem", "product_showcase", "usage_demo", "result_state",
    "lifestyle", "proof_context", "cta_offer", "editing_auxiliary",
    "other_product", "manual_review",
}
LEGACY_ASSET_DIRECTORIES = {
    "pain_problem": "疼痛问题", "product_display": "产品展示",
    "usage_scene": "使用场景", "ingredient_explanation": "成分解释",
    "result_state": "效果状态", "review_conversion": "评论与转化",
    "audio_or_non_video": "音频或非视频素材", "wrong_product": "商品不符",
    "mixed_context": "混合语境", "pending_review": "待人工审核",
}
LEGACY_ASSET_SUBCATEGORIES = {
    "apply_knee": ("usage_scene", "涂膝盖"), "apply_foot": ("usage_scene", "涂脚"),
    "apply_wrist": ("usage_scene", "涂手腕"), "apply_shoulder_neck": ("usage_scene", "涂肩颈"),
    "front_packaging": ("product_display", "正面包装"), "product_label": ("product_display", "标签"),
    "texture": ("product_display", "质地"), "handheld_display": ("product_display", "手持展示"),
    "promotion_page": ("product_display", "促销页面"), "pain_expression": ("pain_problem", "疼痛表情"),
    "movement_limitation": ("pain_problem", "活动受限"), "pain_location": ("pain_problem", "疼痛部位"),
    "principle_context": ("pain_problem", "原理示意"), "review": ("review_conversion", "评论"),
    "rating": ("review_conversion", "评分"), "price": ("review_conversion", "价格"),
    "discount": ("review_conversion", "优惠"), "purchase_page": ("review_conversion", "购买页面"),
    "cta": ("review_conversion", "CTA"),
}
LEGACY_ASSET_FOLDER_HINTS = (
    ("商品不符", "wrong_product"), ("错品", "wrong_product"),
    ("成分", "ingredient_explanation"), ("原理", "ingredient_explanation"),
    ("评论", "review_conversion"), ("评分", "review_conversion"),
    ("优惠", "review_conversion"), ("购买", "review_conversion"),
    ("效果", "result_state"), ("结果", "result_state"),
    ("产品", "product_display"), ("包装", "product_display"),
    ("标签", "product_display"), ("质地", "product_display"),
    ("使用", "usage_scene"), ("涂", "usage_scene"),
    ("按摩", "usage_scene"), ("疼痛", "pain_problem"), ("痛点", "pain_problem"),
)
PRIMARY_USES = {"Hook", "Problem", "Product", "Demo", "Result", "Proof", "Offer", "CTA"}
ADOPTION_MICRO_USES = {
    "pain_shock", "question_open", "visual_anomaly", "contrast_hook",
    "pain_expression", "movement_limitation", "standing_difficulty", "stair_difficulty",
    "work_interruption", "sleep_interruption", "pain_location", "lifestyle_pain",
    "principle_context", "comparison_reference", "full_packshot", "handheld_packshot",
    "packaging_label", "brand_readable", "product_name_readable", "texture_closeup",
    "ingredient_explanation", "open_container", "dispense", "initial_apply", "spread",
    "massage", "absorption_surface", "area_demo", "comfort_state", "movement_improvement",
    "lifestyle_return", "before_after", "review_testimonial", "product_link", "cart_prompt",
    "price_offer", "product_hero", "buy_now",
}


def downstream_eligible(candidate: dict[str, Any]) -> bool:
    """Return true only for candidates explicitly adopted at Gate 1."""
    return (
        isinstance(candidate, dict)
        and candidate.get("selection_status") == "adopted"
        and candidate.get("adopted") is True
        and candidate.get("eligible_for_downstream") is True
    )


def _text(context: dict[str, Any]) -> str:
    values = [
        context.get("source_text", ""),
        context.get("scene_description", ""),
        context.get("ocr_text", ""),
        " ".join(context.get("tags", []) or []),
    ]
    return " ".join(str(value) for value in values).lower()


def infer_product_identity(
    context: dict[str, Any], reference: dict[str, list[str]] | None = None
) -> dict[str, Any]:
    """Infer identity from explicit evidence first, then approved reference tokens."""
    override = context.get("identity_override")
    if override in IDENTITY_STATES:
        return {"status": override, "confidence": 1.0, "evidence": ["user_override"]}

    visible = context.get("visible_product")
    if visible is False:
        return {"status": "none", "confidence": 0.95, "evidence": ["no_product_visible"]}

    reference = reference or {}
    text = _text(context)
    brand_tokens = [str(x).lower() for x in reference.get("brand_tokens", [])]
    product_tokens = [str(x).lower() for x in reference.get("product_tokens", [])]
    other_tokens = [str(x).lower() for x in reference.get("other_product_tokens", [])]
    target_hits = [token for token in brand_tokens + product_tokens if token and token in text]
    other_hits = [token for token in other_tokens if token and token in text]

    if target_hits and not other_hits:
        confidence = min(0.99, 0.88 + 0.04 * len(set(target_hits)))
        return {"status": "target", "confidence": confidence, "evidence": target_hits}
    if other_hits and not target_hits:
        return {"status": "other", "confidence": min(0.99, 0.86 + 0.04 * len(set(other_hits))), "evidence": other_hits}
    if target_hits and other_hits:
        return {"status": "ambiguous", "confidence": 0.5, "evidence": target_hits + other_hits}
    if visible is True:
        return {"status": "ambiguous", "confidence": 0.45, "evidence": ["product_visible_without_reference_match"]}
    return {"status": "none", "confidence": 0.7, "evidence": ["no_identity_evidence"]}


def infer_purpose(context: dict[str, Any]) -> dict[str, Any]:
    """Return one primary purpose plus secondary/script-slot labels."""
    text = _text(context)
    primary = context.get("primary_use") or "Problem"
    tags = {str(x).lower() for x in (context.get("tags") or [])}

    if "疼痛冲击" in text or "pain shock" in text:
        return {"primary": "Hook", "secondary": ["Problem"], "micro_use": "pain_shock", "script_slots": ["Hook", "Problem"], "confidence": 0.9}
    if primary == "Hook" or "hook" in tags:
        micro = "question_open" if "疑问" in text or "question" in text else "pain_shock"
        secondary = ["Problem"] if micro == "pain_shock" else []
        return {"primary": "Hook", "secondary": secondary, "micro_use": micro, "script_slots": ["Hook"] + secondary, "confidence": 0.8}
    if "精油成分" in text or "ingredient" in text or "成分" in text:
        return {"primary": "Product", "secondary": ["Ingredient/Label"], "micro_use": "ingredient_explanation", "script_slots": ["Product"], "confidence": 0.85}
    if "评论" in text or "review" in text:
        return {"primary": "CTA", "secondary": ["Review"], "micro_use": "review_testimonial", "script_slots": ["CTA"], "confidence": 0.85}
    if "价格" in text or "优惠" in text or "促销" in text:
        return {"primary": "CTA", "secondary": ["Offer"], "micro_use": "price_offer", "script_slots": ["CTA"], "confidence": 0.85}
    if "对比" in text or "comparison" in text:
        return {"primary": "Problem", "secondary": ["Reference"], "micro_use": "comparison_reference", "script_slots": ["Problem"], "confidence": 0.8}
    if primary == "Product":
        micro = "texture" if "质地" in text or "纹理" in text else "packaging_label"
        return {"primary": "Product", "secondary": ["Packaging"], "micro_use": micro, "script_slots": ["Product"], "confidence": 0.75}
    if primary == "Demo":
        micro = "massage" if "按摩" in text else "apply" if "涂" in text or "涂抹" in text else "area_demo"
        return {"primary": "Demo", "secondary": ["Use"], "micro_use": micro, "script_slots": ["Demo"], "confidence": 0.75}
    if primary == "Result":
        micro = "before_after" if "前后" in text or "before" in text or "after" in text else "comfort_state"
        return {"primary": "Result", "secondary": ["Outcome"], "micro_use": micro, "script_slots": ["Result"], "confidence": 0.7}
    if "活动" in text or "行走" in text or "运动" in text:
        micro = "movement_limitation"
    elif "原理解释" in text or "principle" in text:
        micro = "principle_context"
    else:
        micro = "pain_expression"
    return {"primary": "Problem", "secondary": ["Pain"], "micro_use": micro, "script_slots": ["Problem"], "confidence": 0.75}


def decide_adoption(
    *,
    identity: dict[str, Any],
    purpose: dict[str, Any],
    product_visible: bool,
    risk: dict[str, Any],
    manual_required: bool = False,
) -> dict[str, Any]:
    """Apply policy after identity and purpose are known."""
    restrictions: list[str] = []
    if risk.get("level") == "restricted_wording":
        restrictions.append("safe_wording")
    if purpose.get("micro_use") == "ingredient_explanation":
        restrictions.append("fact_binding")
    if purpose.get("micro_use") == "review_testimonial":
        restrictions.append("authorization_evidence")
    if purpose.get("micro_use") == "comparison_reference":
        restrictions.append("comparison_only_manual")

    if identity.get("status") == "other" and product_visible:
        return {"status": "ineligible", "reason": "confirmed_other_product", "restrictions": restrictions}
    if manual_required or identity.get("status") == "ambiguous" or restrictions and purpose.get("micro_use") in {"ingredient_explanation", "review_testimonial", "comparison_reference"}:
        return {"status": "manual_only", "reason": "human_gate_required", "restrictions": restrictions}
    if identity.get("status") in {"none", "other"} or risk.get("level") == "restricted_wording":
        return {"status": "eligible_with_risk", "reason": "usable_with_scope", "restrictions": restrictions}
    return {"status": "eligible", "reason": "identity_and_purpose_confirmed", "restrictions": restrictions}


def classify_segment(
    context: dict[str, Any],
    reference: dict[str, list[str]] | None = None,
    override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Classify one time-bounded segment without mutating the input."""
    override = override or {}
    identity = infer_product_identity({**context, **override}, reference)
    purpose = infer_purpose({**context, **override})
    risk = {"level": "restricted_wording" if context.get("risk_restricted") else "normal", "reasons": []}
    if "risk" in override:
        risk.update(override["risk"])
    if override.get("purpose"):
        purpose.update(override["purpose"])
    adoption = decide_adoption(
        identity=identity,
        purpose=purpose,
        product_visible=bool(context.get("visible_product", identity["status"] in {"target", "other", "ambiguous"})),
        risk=risk,
        manual_required=bool(override.get("manual_required", context.get("manual_required", False))),
    )
    return {"product_identity": identity, "purpose": purpose, "risk": risk, "adoption": adoption}


def _classify_legacy_asset(
    source: dict[str, Any], decision: dict[str, Any] | None,
) -> dict[str, Any]:
    decision = decision or {}
    proportions = sorted(
        (dict(item) for item in decision.get("context_proportions", [])),
        key=lambda item: (-item["share"], item["context"]),
    )
    primary = decision.get("primary_context")
    if proportions:
        primary = proportions[0]["context"]
        if len(proportions) > 1 and proportions[0]["share"] - proportions[1]["share"] <= 0.1 + 1e-9:
            primary = "mixed_context"
        source_kind, confidence = "visual_evidence", decision["classification_confidence"]
        evidence = list(decision["visible_evidence"])
    elif primary in LEGACY_ASSET_DIRECTORIES:
        source_kind, confidence = "visual_evidence", decision["classification_confidence"]
        evidence = list(decision["visible_evidence"])
        proportions = [] if primary == "pending_review" else [{"context": primary, "share": 1.0}]
    else:
        relative = str(source.get("source_relative_path", ""))
        primary = next((context for keyword, context in LEGACY_ASSET_FOLDER_HINTS if keyword in relative), None)
        if primary:
            source_kind, confidence, evidence = "folder_hint", 0.35, []
        elif not str(source.get("media_type", "")).startswith("video/"):
            primary, source_kind, confidence, evidence = "audio_or_non_video", "media_type", 0.9, []
        else:
            primary, source_kind, confidence, evidence = "pending_review", "pending_review", 0, []
        proportions = [] if primary == "pending_review" else [{"context": primary, "share": 1.0}]
    subcategory = decision.get("primary_subcategory")
    logical_directory = LEGACY_ASSET_DIRECTORIES[primary]
    if primary != "mixed_context" and subcategory:
        logical_directory += f"/{LEGACY_ASSET_SUBCATEGORIES[subcategory][1]}"
    return {
        "source_id": source["source_id"], "source_file": source["source_relative_path"],
        "source_sha256": source["sha256"], "media_type": source["media_type"],
        "primary_context": primary, "context_proportions": proportions,
        "primary_subcategory": subcategory,
        "secondary_subcategories": list(decision.get("secondary_subcategories", [])),
        "logical_directory": logical_directory, "classification_confidence": confidence,
        "classification_source": source_kind, "visible_evidence": evidence,
        "review_required": True,
    }


def _classify_reviewed_asset(source: dict[str, Any], observation: dict[str, Any] | None) -> dict[str, Any]:
    """Classify one complete source from explicit visual evidence, never its filename."""
    media_type = str(source.get("media_type", ""))
    visual = media_type.startswith(("video/", "image/"))
    base = {
        "source_id": source["source_id"],
        "source_file": source["source_relative_path"],
        "source_sha256": source["sha256"],
        "size_bytes": source["size_bytes"],
        "source_mtime_ns": source["source_mtime_ns"],
        "media_type": media_type,
        "source_kind": source["kind"],
    }
    if not visual:
        return {
            **base,
            "summary": "Non-visual production or editing asset.",
            "primary_category": "editing_auxiliary", "secondary_categories": [],
            "categories": ["editing_auxiliary"],
            "subjects": [],
            "product_identity": {"status": "none", "confidence": 1.0, "evidence": ["non_visual_media"]},
            "body_parts": [], "actions": [], "risks": [],
            "multiple_semantic_stages": False,
            "text_overlays": {"original_subtitles": False, "promotion": False, "watermark": False, "other": []},
            "category_confidence": 1.0, "continue_to_shots": False,
            "evidence_basis": "technical_metadata", "visible_evidence": [],
            "review_status": "pending_review",
        }
    if observation is None:
        return {
            **base,
            "summary": "Visual review required before classification.",
            "primary_category": "manual_review", "secondary_categories": [],
            "categories": ["manual_review"],
            "subjects": [],
            "product_identity": {"status": "ambiguous", "confidence": 0.0, "evidence": ["missing_visual_review"]},
            "body_parts": [], "actions": [], "risks": ["missing_visual_review"],
            "multiple_semantic_stages": False,
            "text_overlays": {"original_subtitles": False, "promotion": False, "watermark": False, "other": []},
            "category_confidence": 0.0, "continue_to_shots": False,
            "evidence_basis": "missing_visual_review", "visible_evidence": [],
            "review_status": "pending_review",
        }

    fields = {
        "summary", "primary_category", "secondary_categories", "subjects", "product_identity", "body_parts",
        "actions", "risks", "multiple_semantic_stages", "text_overlays",
        "category_confidence", "continue_to_shots",
        "visible_evidence",
    }
    if not isinstance(observation, dict) or set(observation) != fields:
        raise ValueError("invalid asset observation fields")
    primary = observation["primary_category"]
    secondary = observation["secondary_categories"]
    categories = [primary, *secondary] if isinstance(secondary, list) else []
    string_lists = ("subjects", "body_parts", "actions", "risks", "visible_evidence")
    if (
        not isinstance(observation["summary"], str) or not observation["summary"].strip()
        or primary not in ASSET_CATEGORIES
        or not isinstance(secondary, list)
        or any(category not in ASSET_CATEGORIES for category in secondary)
        or primary in secondary
        or any(category not in ASSET_CATEGORIES for category in categories)
        or len(categories) != len(set(categories))
        or any(not isinstance(observation[name], list) or any(not isinstance(item, str) or not item for item in observation[name]) for name in string_lists)
        or not observation["visible_evidence"]
    ):
        raise ValueError("invalid asset visual observation")
    identity = observation["product_identity"]
    if not isinstance(identity, dict) or set(identity) != {"status", "confidence", "evidence"}:
        raise ValueError("invalid asset product identity")
    confidence = identity["confidence"]
    category_confidence = observation["category_confidence"]
    overlays = observation["text_overlays"]
    if (
        identity["status"] not in IDENTITY_STATES
        or not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1
        or not isinstance(identity["evidence"], list) or not identity["evidence"]
        or any(not isinstance(item, str) or not item for item in identity["evidence"])
        or not isinstance(category_confidence, (int, float)) or isinstance(category_confidence, bool) or not 0 <= category_confidence <= 1
        or not isinstance(observation["continue_to_shots"], bool)
        or not isinstance(observation["multiple_semantic_stages"], bool)
        or not isinstance(overlays, dict)
        or set(overlays) != {"original_subtitles", "promotion", "watermark", "other"}
        or any(not isinstance(overlays[name], bool) for name in ("original_subtitles", "promotion", "watermark"))
        or not isinstance(overlays["other"], list)
        or any(not isinstance(item, str) or not item for item in overlays["other"])
    ):
        raise ValueError("invalid asset observation confidence")
    if (identity["status"] == "other") != ("other_product" in categories):
        raise ValueError("other product category and identity conflict")
    return {
        **base, **observation,
        "categories": categories,
        "evidence_basis": "visual_review",
        "review_status": "pending_review",
    }


def classify_asset(
    source: dict[str, Any], observation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Accept the current visual-review contract and the prior context contract."""
    legacy = "size_bytes" not in source or bool(
        isinstance(observation, dict)
        and {"primary_context", "context_proportions"}.intersection(observation)
    )
    return (
        _classify_legacy_asset(source, observation)
        if legacy else _classify_reviewed_asset(source, observation)
    )


def _strings(value: Any, name: str, *, allow_empty: bool = True) -> list[str]:
    if (
        not isinstance(value, list)
        or (not allow_empty and not value)
        or any(not isinstance(item, str) or not item for item in value)
    ):
        raise ValueError(f"invalid shot {name}")
    return value


def _confidence(value: Any, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1:
        raise ValueError(f"invalid shot {name}")
    return float(value)


def _missing_shot_classification() -> dict[str, Any]:
    return {
        "product_identity": {
            "status": "ambiguous", "confidence": 0.0,
            "evidence": ["missing_visual_review"], "visibility": "ambiguous",
            "brand_readable": False, "product_name_readable": False,
        },
        "purpose": {
            "primary": "Problem", "secondary": [], "micro_use": "unclassified",
            "script_slots": [], "confidence": 0.0,
        },
        "visual": {
            "actions": [], "body_parts": [], "person_state": "unknown",
            "expression": "unknown", "action_stage": "unknown", "shot_scale": "unknown",
            "angle": "unknown", "subject_position": "unknown", "composition": "unknown",
            "subject_variant": "unknown",
            "crop_9_16": {"suitable": False, "focal_x": None, "confidence": 0.0, "review_required": True},
            "continuity": {"entry": "unknown", "exit": "unknown"},
        },
        "text_overlays": {
            "original_subtitles": False, "promotion": False, "watermark": False,
            "wrong_brand": False, "other": [],
        },
        "risk": {"level": "high", "reasons": ["missing_visual_review"], "treatment_suggestions": []},
        "adoption": {"status": "manual_only", "reason": "human_gate_required", "restrictions": ["visual_review"]},
        "quality": {
            "clarity": 0, "subject_visibility": 0, "vertical_crop": 0,
            "lighting_color": 0, "cleanliness": 0, "total": 0,
            "issues": ["missing_visual_review"],
        },
        "boundary": {
            "start_clean": False, "end_clean": False, "black_frames": False,
            "transition_frames": False, "accurate": False,
        },
        "tags": [], "visible_evidence": [], "evidence_basis": "missing_visual_review",
    }


def classify_shot(observation: dict[str, Any] | None) -> dict[str, Any]:
    """Validate one exact visual observation and derive a fail-closed adoption state."""
    if observation is None:
        return _missing_shot_classification()
    required = {
        "product_identity", "purpose", "visual", "text_overlays", "risk", "quality",
        "boundary", "tags", "visible_evidence", "manual_required",
    }
    if not isinstance(observation, dict) or set(observation) != required:
        raise ValueError("invalid shot observation fields")

    identity = observation["product_identity"]
    if not isinstance(identity, dict) or set(identity) != {
        "status", "confidence", "evidence", "visibility", "brand_readable", "product_name_readable"
    }:
        raise ValueError("invalid shot product identity")
    if (
        identity["status"] not in IDENTITY_STATES
        or identity["visibility"] not in {"full", "partial", "corner", "obscured", "none", "ambiguous"}
        or any(not isinstance(identity[name], bool) for name in ("brand_readable", "product_name_readable"))
    ):
        raise ValueError("invalid shot product identity")
    _confidence(identity["confidence"], "identity confidence")
    _strings(identity["evidence"], "identity evidence", allow_empty=False)

    purpose = observation["purpose"]
    if not isinstance(purpose, dict) or set(purpose) != {
        "primary", "secondary", "micro_use", "script_slots", "confidence"
    }:
        raise ValueError("invalid shot purpose")
    if (
        purpose["primary"] not in PRIMARY_USES
        or purpose["micro_use"] not in ADOPTION_MICRO_USES
        or any(item not in PRIMARY_USES for item in _strings(purpose["secondary"], "secondary purposes"))
        or any(item not in PRIMARY_USES for item in _strings(purpose["script_slots"], "script slots"))
    ):
        raise ValueError("invalid shot purpose")
    _confidence(purpose["confidence"], "purpose confidence")

    visual = observation["visual"]
    if not isinstance(visual, dict) or set(visual) != {
        "actions", "body_parts", "person_state", "expression", "action_stage", "shot_scale",
        "angle", "subject_position", "composition", "subject_variant", "crop_9_16", "continuity"
    }:
        raise ValueError("invalid shot visual fields")
    _strings(visual["actions"], "actions")
    _strings(visual["body_parts"], "body parts")
    for name in ("person_state", "expression", "angle", "subject_position", "composition", "subject_variant"):
        if not isinstance(visual[name], str) or not visual[name]:
            raise ValueError(f"invalid shot {name}")
    if visual["action_stage"] not in {"start", "process", "complete", "static", "unknown"}:
        raise ValueError("invalid shot action stage")
    if visual["shot_scale"] not in {"wide", "medium", "close", "close_up", "macro", "unknown"}:
        raise ValueError("invalid shot scale")
    crop = visual["crop_9_16"]
    if not isinstance(crop, dict) or set(crop) != {"suitable", "focal_x", "confidence", "review_required"}:
        raise ValueError("invalid shot crop")
    if any(not isinstance(crop[name], bool) for name in ("suitable", "review_required")):
        raise ValueError("invalid shot crop")
    if crop["focal_x"] is not None:
        _confidence(crop["focal_x"], "crop focal_x")
    _confidence(crop["confidence"], "crop confidence")
    continuity = visual["continuity"]
    if not isinstance(continuity, dict) or set(continuity) != {"entry", "exit"} or any(
        not isinstance(continuity[name], str) or not continuity[name] for name in ("entry", "exit")
    ):
        raise ValueError("invalid shot continuity")

    overlays = observation["text_overlays"]
    if not isinstance(overlays, dict) or set(overlays) != {
        "original_subtitles", "promotion", "watermark", "wrong_brand", "other"
    } or any(not isinstance(overlays[name], bool) for name in (
        "original_subtitles", "promotion", "watermark", "wrong_brand"
    )):
        raise ValueError("invalid shot text overlays")
    _strings(overlays["other"], "other overlays")

    risk = observation["risk"]
    if not isinstance(risk, dict) or set(risk) != {"level", "reasons", "treatment_suggestions"}:
        raise ValueError("invalid shot risk")
    if risk["level"] not in {"normal", "restricted_wording", "high"}:
        raise ValueError("invalid shot risk")
    _strings(risk["reasons"], "risk reasons")
    _strings(risk["treatment_suggestions"], "risk treatments")

    quality = observation["quality"]
    score_names = ("clarity", "subject_visibility", "vertical_crop", "lighting_color", "cleanliness")
    if not isinstance(quality, dict) or set(quality) != {*score_names, "total", "issues"}:
        raise ValueError("invalid shot quality")
    limits = (25, 25, 20, 15, 15)
    if any(
        not isinstance(quality[name], int) or isinstance(quality[name], bool) or not 0 <= quality[name] <= limit
        for name, limit in zip(score_names, limits)
    ) or quality["total"] != sum(quality[name] for name in score_names):
        raise ValueError("invalid shot quality")
    _strings(quality["issues"], "quality issues")

    boundary = observation["boundary"]
    if not isinstance(boundary, dict) or set(boundary) != {
        "start_clean", "end_clean", "black_frames", "transition_frames", "accurate"
    } or any(not isinstance(value, bool) for value in boundary.values()):
        raise ValueError("invalid shot boundary")
    _strings(observation["tags"], "tags")
    _strings(observation["visible_evidence"], "visible evidence", allow_empty=False)
    if not isinstance(observation["manual_required"], bool):
        raise ValueError("invalid shot manual_required")

    adoption = decide_adoption(
        identity=identity,
        purpose=purpose,
        product_visible=identity["visibility"] not in {"none", "ambiguous"},
        risk=risk,
        manual_required=(
            observation["manual_required"] or risk["level"] == "high"
            or not boundary["accurate"] or quality["total"] < 50
        ),
    )
    return {
        "product_identity": identity, "purpose": purpose, "visual": visual,
        "text_overlays": overlays, "risk": risk, "adoption": adoption,
        "quality": quality, "boundary": boundary, "tags": observation["tags"],
        "visible_evidence": observation["visible_evidence"], "evidence_basis": "visual_review",
    }


def _facet_matches(actual: Any, expected: Any) -> bool:
    return expected in actual if isinstance(actual, list) else actual == expected


def query_purpose_index(
    index: dict[str, Any], *, must: dict[str, Any] | None = None,
    prefer: dict[str, Any] | None = None, exclude: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Filter visually qualified index entries and rank preferred facet matches."""
    must, prefer, exclude = must or {}, prefer or {}, exclude or {}
    matches = []
    for position, entry in enumerate(index.get("entries", [])):
        facets = entry.get("facets", {})
        if not entry.get("visually_qualified"):
            continue
        if any(not _facet_matches(facets.get(name), value) for name, value in must.items()):
            continue
        if any(_facet_matches(facets.get(name), value) for name, value in exclude.items()):
            continue
        score = sum(_facet_matches(facets.get(name), value) for name, value in prefer.items())
        matches.append((score, position, entry))
    return [entry for _, _, entry in sorted(matches, key=lambda item: (-item[0], item[1]))]
