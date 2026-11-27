"""Derive topic clues from locally redacted, deduplicated audit previews."""
import re

from .ops import norm, redact


# Skip known client scaffolding. A flattened preview has no role boundary.
SCAFFOLD = re.compile(
    r"^(?:[#>*\s]*(?:files mentioned|overview\b|memory writing agent|system instructions|developer instructions)"
    r"|you are (?:a|an|in|codex|chatgpt)\b|analyze this rollout\b"
    r"|(?:system|assistant|developer|tool)\s*[:：]|<[/!?a-z_]|\x60{3}|\{[\s\"]|#\s*AGENTS\.md\b)",
    re.IGNORECASE,
)
MASK = re.compile(r"\*{3,}(?:…|\.\.\.)?$")
PRIVATE_TOKEN = re.compile(r"\b[A-Za-z0-9_=-]{24,}\b", re.ASCII)


def visible_fragment(preview):
    first = (preview or "").strip().replace("\r\n", "\n").partition("\n\n")[0]
    # Stop before a second paragraph or client footer, even if it was truncated.
    lines = []
    for line in MASK.sub("", first).strip().splitlines():
        if SCAFFOLD.match(line.strip()):
            break
        lines.append(line)
    text = PRIVATE_TOKEN.sub("[已隐藏]", norm(redact(" ".join(lines))))
    lexical = re.sub(r"\[[^\]]*\]", "", text)
    if len(re.findall(r"[^\W\d_]", lexical)) < 4:
        return ""
    return text


def fragment_items(groups):
    """Merge matching visible excerpts, retaining local origins and covered dates."""
    items = {}
    for group in groups:
        if group["state"] != "candidate":
            continue
        text = visible_fragment(group["text"])
        if not text:
            continue
        entry = items.setdefault(text, dict(
            text=text, count=0, platform=group["platform"], event_id=group["event_id"],
            first=group["first"], last=group["last"], origins=[]))
        entry["count"] += group["count"]
        entry["first"] = min(entry["first"], group["first"])
        entry["last"] = max(entry["last"], group["last"])
        entry["origins"].extend(group.get("origins") or [[group["platform"], group["event_id"]]])
    return list(items.values())
