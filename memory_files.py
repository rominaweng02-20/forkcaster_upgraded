"""Memory as files, the way the lecture's Claude Code memory works: one folder per person, a MEMORY.md
index, and one small markdown file per memory with name / description / type in its frontmatter.

    memory/<profile_id>/
        MEMORY.md                      index: one line per memory, "- [name](file) - description"
        feedback_loves-patios.md       type: feedback   rule, then Why and How to apply
        project_request-2026-12-03-soho-dinner.md   type: project    a past request (history)
        user_dietary.md                type: user       who they are, what they eat

No model in this module. Storage, the index, the manifest the retrieval step reads, and staleness
live here; llm_agents.py and memory_layer.py decide WHAT to save and WHICH memories to read.
Every function takes one profile id and touches only that profile's folder: that is the isolation rule
for group plans.

The ratings table in memory.py stays the source of truth for ratings. These files hold what a rating
cannot: why someone liked a place, what they said to remember, what was planned before.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

TYPES = ("user", "feedback", "project", "reference")
INDEX = "MEMORY.md"
MAX_INDEX_LINES = 200
MAX_FILE_CHARS = 2000
STALE_AFTER_DAYS = 1                     # the lecture warns on memories older than a day


def root() -> Path:
    return Path(os.environ.get("FORKCASTER_MEMORY_DIR") or Path(__file__).resolve().parent / "memory")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:48] or "note"


def profile_dir(profile_id: str, create: bool = False) -> Path:
    """The one folder this profile's memories live in. Anything that is not a plain id is refused."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", profile_id or ""):
        raise ValueError("bad profile id")
    d = root() / profile_id
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class Memory:
    file: str
    name: str
    description: str
    type: str
    updated: str            # YYYY-MM-DD, always an absolute date
    body: str = ""

    def age_days(self, today: date | None = None) -> int | None:
        try:
            return ((today or date.today()) - date.fromisoformat(self.updated)).days
        except ValueError:
            return None


def render(m: Memory) -> str:
    return (f"---\nname: {m.name}\ndescription: {m.description}\ntype: {m.type}\nupdated: {m.updated}\n---\n\n"
            f"{m.body.strip()}\n")


def parse(file: str, text: str) -> Memory | None:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        return None
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    if meta.get("type") not in TYPES or not meta.get("name"):
        return None
    return Memory(file, meta["name"], meta.get("description", ""), meta["type"], meta.get("updated", ""), m.group(2).strip())


def _safe_file(profile_id: str, file: str) -> Path:
    d = profile_dir(profile_id).resolve()
    p = (d / file).resolve()
    if p.parent != d or p.suffix != ".md" or p.name == INDEX:
        raise ValueError("bad memory file")
    return p


def scan(profile_id: str) -> list[Memory]:
    """scanMemoryFiles: read every file's frontmatter (and body) for one profile."""
    d = profile_dir(profile_id)
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.glob("*.md")):
        if f.name == INDEX:
            continue
        mem = parse(f.name, f.read_text())
        if mem:
            out.append(mem)
    return out


def manifest(profile_id: str) -> list[dict]:
    """What the retrieval model sees: file, description and type only, never the body."""
    return [{"file": m.file, "name": m.name, "description": m.description, "type": m.type, "updated": m.updated}
            for m in scan(profile_id)]


def read(profile_id: str, file: str, today: date | None = None) -> dict | None:
    try:
        p = _safe_file(profile_id, file)
    except ValueError:
        return None
    if not p.is_file():
        return None
    mem = parse(p.name, p.read_text())
    if not mem:
        return None
    age = mem.age_days(today)
    note = f"saved {age} days ago, may be out of date" if age is not None and age > STALE_AFTER_DAYS else ""
    return {"file": mem.file, "name": mem.name, "type": mem.type, "text": mem.body[:MAX_FILE_CHARS],
            "updated": mem.updated, "stale": note}


def write(profile_id: str, name: str, description: str, type: str, body: str, today: date | None = None) -> str:
    """Create or replace one memory, then refresh the index. Returns the file name."""
    if type not in TYPES:
        raise ValueError(f"memory type must be one of {TYPES}")
    if not (name or "").strip() or not (body or "").strip():
        raise ValueError("a memory needs a name and a body")
    file = f"{type}_{slug(name)}.md"
    d = profile_dir(profile_id, create=True)
    mem = Memory(file, name.strip()[:80], " ".join((description or name).split())[:150], type,
                 (today or date.today()).isoformat(), body.strip()[:MAX_FILE_CHARS])
    (d / file).write_text(render(mem))
    rebuild_index(profile_id)
    return file


def forget(profile_id: str, file: str) -> bool:
    try:
        p = _safe_file(profile_id, file)
    except ValueError:
        return False
    if not p.is_file():
        return False
    p.unlink()
    rebuild_index(profile_id)
    return True


def rebuild_index(profile_id: str) -> None:
    """MEMORY.md is an index, not a dump: one short line per file, newest first, never past the cap."""
    d = profile_dir(profile_id, create=True)
    mems = sorted(scan(profile_id), key=lambda m: m.updated, reverse=True)
    lines = [f"- [{m.name}]({m.file}) - {m.description}" for m in mems][:MAX_INDEX_LINES]
    (d / INDEX).write_text("# Memory index\n\n" + "\n".join(lines) + ("\n" if lines else ""))


def seed(seed_dir: Path | None = None) -> list[str]:
    """Copy bundled demo memories into a profile folder that does not exist yet (Cloud Run starts empty)."""
    src = seed_dir or Path(__file__).resolve().parent / "seed_memory"
    copied = []
    if not src.is_dir():
        return copied
    for folder in sorted(p for p in src.iterdir() if p.is_dir()):
        dest = root() / folder.name
        if not dest.exists():
            shutil.copytree(folder, dest)
            copied.append(folder.name)
    return copied


# ---- state for the background "dreaming" pass: when it last ran, and how many sessions since

def _state_path(profile_id: str) -> Path:
    return profile_dir(profile_id, create=True) / ".dream.json"


def dream_state(profile_id: str) -> dict:
    try:
        return json.loads(_state_path(profile_id).read_text())
    except (OSError, ValueError):
        return {"last_run": None, "sessions_since": 0}


def note_session(profile_id: str) -> None:
    s = dream_state(profile_id)
    s["sessions_since"] = int(s.get("sessions_since", 0)) + 1
    _state_path(profile_id).write_text(json.dumps(s))


def dream_due(profile_id: str, now: datetime | None = None, min_hours: float = 24, min_sessions: int = 5) -> bool:
    """Same gates as the lecture: enough time since the last run, enough sessions since, no run in progress."""
    if (profile_dir(profile_id) / ".dream.lock").exists():
        return False
    s = dream_state(profile_id)
    if s.get("sessions_since", 0) < min_sessions:
        return False
    last = s.get("last_run")
    if not last:
        return True
    return ((now or datetime.now()) - datetime.fromisoformat(last)).total_seconds() >= min_hours * 3600
