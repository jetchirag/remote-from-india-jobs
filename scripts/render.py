"""Renders the job list in README.md from the InstantJobsAlert feed.

    python -I scripts/render.py --feed feed.json [--root .] [--now 2026-11-27T08:37:00Z]

Standard library only. Exits non-zero without writing anything when the feed or README is not
what it expects, so a bad fetch never wipes the list.

- README.md: only the text between <!-- JOBS:START --> and <!-- JOBS:END --> is replaced.
- data/listings.json: the rows listed last time, so rows that leave the feed can be archived.
- archive/YYYY-MM.md: rows that left the feed (30 days old, past the 300-row cap, or closed
  for a few days), by the month they were first found. Each row is written once.

"Found" is how long ago the role first appeared on the company's career page. We don't know
when a company actually posted a role, so this never claims a posting time.
"""
import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

START = "<!-- JOBS:START -->"
END = "<!-- JOBS:END -->"
IST = timezone(timedelta(hours=5, minutes=30))  # India has no daylight saving
EMPTY_FEED_GUARD = 20
JOB_FIELDS = ("company", "title", "location", "is_remote", "first_seen_at", "closed_at", "apply_url", "company_page_url")
TABLE_HEAD = "| Company | Role | Location | Found | Apply |\n| --- | --- | --- | --- | --- |"
ARCHIVE_HEAD = "| Company | Role | Location | First found | Status |\n| --- | --- | --- | --- | --- |"
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December")


class RenderError(Exception):
    pass


# ---------- parsing ----------

def parse_time(value, field):
    if not isinstance(value, str) or not value:
        raise RenderError(f"{field}: expected an ISO time, got {value!r}")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise RenderError(f"{field}: not an ISO time: {value!r}")
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def check_url(value, field):
    if not isinstance(value, str) or not value.startswith(("https://", "http://")) or any(c.isspace() for c in value):
        raise RenderError(f"{field}: not an http(s) link: {value!r}")
    return value


def clean_job(raw, index):
    where = f"jobs[{index}]"
    if not isinstance(raw, dict):
        raise RenderError(f"{where}: expected an object")
    missing = [f for f in JOB_FIELDS if f not in raw]
    if missing:
        raise RenderError(f"{where}: missing {', '.join(missing)}")
    for field in ("company", "title"):
        if not isinstance(raw[field], str) or not raw[field].strip():
            raise RenderError(f"{where}.{field}: expected text")
    if not isinstance(raw["location"], str):
        raise RenderError(f"{where}.location: expected text")
    if not isinstance(raw["is_remote"], bool):
        raise RenderError(f"{where}.is_remote: expected true or false")
    parse_time(raw["first_seen_at"], f"{where}.first_seen_at")
    if raw["closed_at"] is not None:
        parse_time(raw["closed_at"], f"{where}.closed_at")
    check_url(raw["apply_url"], f"{where}.apply_url")
    check_url(raw["company_page_url"], f"{where}.company_page_url")
    return {f: raw[f] for f in JOB_FIELDS}


def load_feed(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RenderError(f"could not read the feed: {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list) or not isinstance(data.get("list"), str):
        raise RenderError("feed: expected {\"list\": ..., \"jobs\": [...]}")
    jobs = [clean_job(j, i) for i, j in enumerate(data["jobs"])]
    seen, unique = set(), []
    for job in jobs:
        if job["apply_url"] not in seen:
            seen.add(job["apply_url"])
            unique.append(job)
    unique.sort(key=lambda j: parse_time(j["first_seen_at"], "first_seen_at"), reverse=True)
    return data["list"], unique


def load_state(path):
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [clean_job(j, i) for i, j in enumerate(data.get("rows", []))]
    except (OSError, ValueError, AttributeError, RenderError) as exc:
        raise RenderError(f"{path}: unreadable state, left untouched ({exc})")


def split_readme(text):
    if text.count(START) != 1 or text.count(END) != 1 or text.index(START) > text.index(END):
        raise RenderError(f"README.md must contain {START} and then {END}, once each")
    head, rest = text.split(START, 1)
    block, tail = rest.split(END, 1)
    return head, block, tail


# ---------- formatting ----------

def cell(text):
    text = " ".join(str(text).split())
    for a, b in (("\\", "\\\\"), ("|", "\\|"), ("<", "&lt;"), (">", "&gt;"), ("[", "\\["), ("]", "\\]")):
        text = text.replace(a, b)
    return text or "—"


def link(text, url):
    return f"[{cell(text)}]({url.replace('(', '%28').replace(')', '%29')})"


def found_label(first_seen, now):
    age = now - first_seen
    if age < timedelta(hours=1):
        return "just now"
    if age < timedelta(days=1):
        return f"{int(age.total_seconds() // 3600)}h ago"
    return f"{age.days}d ago"


def location_text(job):
    loc = job["location"].strip()
    if job["is_remote"] and "remote" not in loc.lower():
        loc = f"{loc} (remote)" if loc else "Remote"
    return loc


def apply_cell(job):
    return "🔒 Closed" if job["closed_at"] else link("Apply", job["apply_url"])


def ist_date(dt):
    d = dt.astimezone(IST)
    return f"{d.day} {MONTHS[d.month - 1][:3]} {d.year}"


def render_block(jobs, now):
    """(block, block without the timestamp line) for README.md."""
    rows = [
        f"| {link(j['company'], j['company_page_url'])} | {cell(j['title'])} | {cell(location_text(j))} | "
        f"{found_label(parse_time(j['first_seen_at'], 'first_seen_at'), now)} | {apply_cell(j)} |"
        for j in jobs
    ]
    if not rows:
        rows = ["| — | No open roles right now. The list is checked every hour. | — | — | — |"]
    body = f"{TABLE_HEAD}\n" + "\n".join(rows) + "\n\nRoles that leave this table are kept in the [archive](archive/)."
    n = now.astimezone(IST)
    stamp = f"Last updated: {ist_date(now)}, {n:%H:%M} IST"
    return f"\n{stamp}\n\n{body}\n", f"\n\n\n{body}\n"


def strip_stamp(block):
    lines = block.split("\n")
    return "\n".join("" if line.startswith("Last updated: ") else line for line in lines)


def archive_row(job):
    first = parse_time(job["first_seen_at"], "first_seen_at")
    # The role links to its apply page even when closed (the link then says the role closed),
    # which also keys the row so it is never archived twice.
    status = "🔒 Closed" if job["closed_at"] else "Open when archived"
    return (f"| {link(job['company'], job['company_page_url'])} | {link(job['title'], job['apply_url'])} | "
            f"{cell(location_text(job))} | {ist_date(first)} | {status} |")


def archive_month(job):
    return parse_time(job["first_seen_at"], "first_seen_at").astimezone(IST).strftime("%Y-%m")


def archive_updates(root, departed):
    """{path: new text} for archive files that gain rows. Rows already in a file are skipped."""
    by_month = {}
    for job in departed:
        by_month.setdefault(archive_month(job), []).append(job)
    updates = {}
    for month, jobs in sorted(by_month.items()):
        path = root / "archive" / f"{month}.md"
        if path.exists():
            text = path.read_text(encoding="utf-8")
        else:
            year, mon = month.split("-")
            text = (f"# Roles first found in {MONTHS[int(mon) - 1]} {year}\n\n"
                    f"Roles that have left the main list. Each role links to its apply page; closed roles are marked 🔒.\n\n{ARCHIVE_HEAD}\n")
        if not text.endswith("\n"):
            text += "\n"
        new_rows = []
        for job in sorted(jobs, key=lambda j: j["first_seen_at"], reverse=True):
            marker = f"({job['apply_url'].replace('(', '%28').replace(')', '%29')})"
            if marker in text or any(marker in r for r in new_rows):
                continue
            new_rows.append(archive_row(job))
        if new_rows:
            updates[path] = text + "\n".join(new_rows) + "\n"
    return updates


# ---------- writing ----------

def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def state_text(slug, jobs):
    return json.dumps({"list": slug, "rows": jobs}, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def render(root, feed_path, now):
    """Updates README.md, data/listings.json and archive/. Returns a short summary."""
    root = Path(root)
    slug, jobs = load_feed(feed_path)
    readme_path = root / "README.md"
    try:
        readme = readme_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RenderError(f"could not read README.md: {exc}")
    head, old_block, tail = split_readme(readme)
    state_path = root / "data" / "listings.json"
    previous = load_state(state_path)

    if not jobs and len(previous) >= EMPTY_FEED_GUARD:
        return f"feed is empty but {len(previous)} roles were listed; left everything as it was"

    current = {j["apply_url"] for j in jobs}
    departed = [j for j in previous if j["apply_url"] not in current]
    updates = archive_updates(root, departed)

    block, unstamped = render_block(jobs, now)
    if strip_stamp(old_block) == unstamped:
        block = old_block  # same rows and labels: keep the old time so nothing changes
    new_readme = f"{head}{START}{block}{END}{tail}"

    new_state = state_text(slug, jobs)
    old_state = state_path.read_text(encoding="utf-8") if state_path.exists() else None
    for path, text in updates.items():
        write_atomic(path, text)
    if new_state != old_state:
        write_atomic(state_path, new_state)
    if new_readme != readme:
        write_atomic(readme_path, new_readme)
    return f"{len(jobs)} roles listed, {len(departed)} moved to the archive"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Render the job list into README.md.")
    parser.add_argument("--feed", required=True, help="feed JSON file")
    parser.add_argument("--root", default=".", help="repository root (default: current folder)")
    parser.add_argument("--now", help="ISO time to render at (tests)")
    args = parser.parse_args(argv)
    try:
        now = parse_time(args.now, "--now") if args.now else datetime.now(timezone.utc)
        print(render(args.root, args.feed, now))
    except RenderError as exc:
        print(f"render.py: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
