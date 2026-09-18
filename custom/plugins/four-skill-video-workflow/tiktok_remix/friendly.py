"""Small user-facing projection over the existing workflow."""

from html import escape
from pathlib import Path
from typing import Optional

from .io import atomic_write_text
from .locks import validate_lock_chain


VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
GATES = tuple(f"Gate {index}" for index in range(7))
GATE_SKILLS = {
    0: "准备",
    1: "Skill 1",
    2: "Skill 2",
    3: "Skill 2",
    4: "Skill 3",
    5: "Skill 4",
    6: "Skill 4",
}
SKILL_1_PLANS = {
    "A": "标准全量甄选（推荐）",
    "B": "快速精选",
    "C": "多角度素材池",
}
PUBLIC_PAGES = (
    ("01-input", "输入确认", None, ()),
    ("02-content", "内容方案", "content", ("gate_01", "gate_02", "gate_03")),
    ("03-audio-rough", "声音与粗剪", "audio", ("gate_04", "gate_05")),
    ("04-delivery", "最终成片", "delivery", ("gate_06",)),
)


def _count_files(directory: Path, extensions: set[str]) -> int:
    directory = Path(directory)
    if not directory.is_dir():
        raise ValueError(f"目录不可读：{directory}")
    return sum(
        path.is_file() and path.suffix.lower() in extensions
        for path in directory.rglob("*")
    )


def gate0_intake(
    video_dir: Path,
    product_image_dir: Path,
    *,
    output_language: Optional[str] = None,
    commercial_authorization: Optional[str] = None,
) -> dict:
    """Count Gate 0 inputs without reading media contents or creating a Job."""
    videos = _count_files(video_dir, VIDEO_EXTENSIONS)
    images = _count_files(product_image_dir, IMAGE_EXTENSIONS)
    missing = []
    if not output_language:
        missing.append("output_language")
    if not commercial_authorization:
        missing.append("commercial_authorization")
    defaults = {
        "platform": "TikTok",
        "aspect_ratio": "9:16",
        "duration_seconds": 30,
        "count": 1,
        "music_mode": "licensed_bgm",
    }
    rows = (
        ("正式输入", f"{videos} 个视频、{images} 张产品图"),
        ("输出设置", f"{output_language or '待确认'}、TikTok、9:16、30 秒、1 条"),
        ("音乐", "默认加入并审核已授权 BGM；如需纯口播必须明确选择"),
        ("商业授权", commercial_authorization or "待确认"),
        ("缺失项", "、".join(missing) if missing else "无"),
    )
    table = ["| 项目 | 确认内容 |", "|---|---|"] + [f"| {name} | {value} |" for name, value in rows]
    plans = [f"- **{key}｜{value}**" for key, value in SKILL_1_PLANS.items()]
    review = "\n".join(table + ["", *plans, "", "请回复：**批准 Gate 0，选择 Skill 1 方案 A/B/C。**"])
    return {
        "gate": "Gate 0",
        "inputs": {"videos": videos, "product_images": images},
        "defaults": defaults,
        "missing": missing,
        "skill_1_plans": SKILL_1_PLANS,
        "review_markdown": review,
    }


def progress_view(workflow_state: Optional[dict] = None) -> dict:
    """Translate internal workflow state into seven user-visible Gate steps."""
    state = workflow_state or {"status": "pending", "gate_id": "gate_00"}
    if state.get("status") == "workflow_completed":
        return {
            "current": "已完成",
            "current_page": "已完成",
            "completed_gates": list(GATES),
            "next": "下载交付包",
            "remaining_gate_count": 0,
            "remaining_page_count": 0,
            "progress_percent": 100,
            "progress_bar": "███████ 100%",
            "public_progress_bar": "████ 100%",
        }
    raw_gate = state.get("gate_id") or "gate_00"
    try:
        gate_number = int(str(raw_gate).rsplit("_", 1)[-1])
    except ValueError as error:
        raise ValueError("invalid gate id") from error
    if gate_number not in GATE_SKILLS:
        raise ValueError("invalid gate id")
    completed = list(GATES[:gate_number])
    percent = round(len(completed) / len(GATES) * 100)
    page_index = 0 if gate_number == 0 else 1 if gate_number <= 3 else 2 if gate_number <= 5 else 3
    public_percent = round(page_index / len(PUBLIC_PAGES) * 100)
    return {
        "current": f"{GATE_SKILLS[gate_number]} / Gate {gate_number}",
        "current_page": PUBLIC_PAGES[page_index][1],
        "completed_gates": completed,
        "next": f"审核并批准 Gate {gate_number}",
        "remaining_gate_count": len(GATES) - len(completed),
        "remaining_page_count": len(PUBLIC_PAGES) - page_index,
        "progress_percent": percent,
        "progress_bar": "█" * len(completed) + "░" * (len(GATES) - len(completed)) + f" {percent}%",
        "public_progress_bar": "█" * page_index + "░" * (len(PUBLIC_PAGES) - page_index) + f" {public_percent}%",
    }


def write_review_pages(job_dir: Path) -> dict:
    """Write the four stable user-facing pages without rebuilding Gate evidence."""
    job = Path(job_dir).resolve()
    if not job.is_dir():
        raise ValueError(f"Job 目录不存在：{job}")
    lock_errors = validate_lock_chain(job)
    pages = []
    nav = "".join(
        f'<a href="../{slug}/index.html">{escape(title)}</a>'
        for slug, title, _, _ in PUBLIC_PAGES
    )
    for slug, title, lock_type, gates in PUBLIC_PAGES:
        lock_path = job / "state" / "locks" / f"{lock_type}.json" if lock_type else None
        lock_status = "已锁定" if lock_path and lock_path.is_file() else "等待审核"
        evidence = []
        for gate in gates:
            if (job / "reviews" / gate / "index.html").is_file():
                evidence.append(
                    f'<a class="evidence" href="../../{gate}/index.html">查看阶段证据</a>'
                )
        issue_html = "".join(f"<li>{escape(item)}</li>" for item in lock_errors) or "<li>未发现已发布 Lock 异常</li>"
        lock_label = f"{lock_type.title()} Lock" if lock_type else "Gate 0 输入确认"
        html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}｜麟源混剪</title><style>
body{{margin:0;background:#f4f6fa;color:#182033;font:16px/1.55 system-ui,sans-serif}}main{{max-width:1080px;margin:auto;padding:40px 24px}}
nav{{display:flex;gap:10px;flex-wrap:wrap;margin:20px 0}}nav a,.evidence{{color:#174ea6;text-decoration:none;background:#e9f0ff;border-radius:10px;padding:10px 14px}}
.card{{background:white;border:1px solid #dfe4ee;border-radius:16px;padding:24px;box-shadow:0 8px 28px #24304a12}}.status{{color:#176b3a;font-weight:700}}
</style></head><body><main><p>麟源混剪 V1.0.2 · 统一审核</p><h1>{escape(title)}</h1><nav>{nav}</nav>
<section class="card"><h2>{escape(lock_label)}</h2><p class="status">{lock_status}</p><ul>{issue_html}</ul>{''.join(evidence) or '<p>阶段证据尚未生成。</p>'}</section>
</main></body></html>"""
        path = job / "reviews" / "friendly" / slug / "index.html"
        atomic_write_text(path, html)
        pages.append(str(path))
    return {"page_count": len(pages), "pages": pages, "lock_errors": lock_errors}
