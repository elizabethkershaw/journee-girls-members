#!/usr/bin/env python3
"""Sync members.csv from a Notion database export.

Notion has no code-execution / MCP access on its own, so this script does NOT
call the Notion API directly. Instead, the workflow is:

1. An agent (Claude, in Cursor) with the Notion MCP connected queries the
   members database view and writes the raw JSON rows to a file
   (e.g. /tmp/notion_export.json) using notion-query-database-view.
2. Run this script against that JSON file to translate it into members.csv:

       python3 sync_notion.py /tmp/notion_export.json

3. Run the existing static-site build step as usual:

       python3 build.py

Notion property -> CSV column mapping:
    Name                  -> name
    title                 -> title
    "bio MAX 180 CHARS"   -> bio
    color                 -> color
    date:join_date:start  -> join_date (stored only; not used for site order)
    link1_name/url .. link6_name/url -> link1..6
    image                 -> image (filename only; see below)
    HD Type               -> hd_profile + hd_type (multi-select; see parse_hd_type)
    "Hide from site"      -> hide_from_site (checkbox; ticked = "yes", left off the page)

Image handling: Notion stores the "image" property as an uploaded file
attachment, not a plain filename. The Notion MCP cannot download these
binary attachments directly (notion-download-attachment only handles small
text attachments the MCP itself created). Instead, this script extracts the
original filename that Notion embeds in the file reference (e.g.
"elizabeth-kershaw.jpg") and points the CSV at that filename inside
images/. This works because photos were already placed in images/ using
matching filenames. If a brand-new member's photo filename doesn't already
exist in images/, add the file manually (same filename Notion shows) before
running build.py.

Photo tracking (for the daily automated sync): image_sources.json records,
per Notion page, which file in images/ holds that member's photo and which
Notion attachment it came from. On each sync, a member whose photo is new or
whose Notion attachment changed is written to .pending_images.json. The
agent then gets signed download URLs for those pages (notion-fetch with
include_file_urls) and runs:

    python3 sync_notion.py --fetch-images <urls.json>

where urls.json maps each Notion page URL to its signed image URL. That
downloads each photo into images/ and records it in image_sources.json.
Existing members keep the filename already in members.csv.
"""

import csv
import json
import re
import subprocess
import sys
import unicodedata
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
CSV_PATH = HERE / "members.csv"
IMAGES_DIR = HERE / "images"
MANIFEST_PATH = HERE / "image_sources.json"
PENDING_PATH = HERE / ".pending_images.json"

FIELDNAMES = [
    "name", "title", "bio", "image", "color", "join_date",
    "hd_profile", "hd_type", "hide_from_site",
    "link1_name", "link1_url", "link2_name", "link2_url",
    "link3_name", "link3_url", "link4_name", "link4_url",
    "link5_name", "link5_url", "link6_name", "link6_url",
]

HD_TYPES = (
    "Manifesting Generator",
    "Generator",
    "Manifestor",
    "Projector",
    "Reflector",
)


def parse_hd_type(raw):
    """Split Notion's HD Type multi-select into profile + type."""
    if not raw:
        return "", ""
    try:
        tags = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return "", ""
    if not tags:
        return "", ""

    hd_type = ""
    profile = ""
    profile_parts = []

    for tag in tags:
        text = (tag or "").strip()
        if not text:
            continue
        lowered = text.lower()
        matched = next((t for t in HD_TYPES if lowered == t.lower()), None)
        if matched:
            hd_type = matched
            continue
        if re.fullmatch(r"\d+/\d+", text):
            profile = text
            continue
        if re.fullmatch(r"\d+/?", text):
            profile_parts.append(text.rstrip("/"))
            continue

    if not profile:
        if len(profile_parts) >= 2:
            profile = f"{profile_parts[0]}/{profile_parts[1]}"
        elif len(profile_parts) == 1:
            profile = profile_parts[0]

    return profile, hd_type


def extract_image_filename(raw):
    """Pull the original filename out of Notion's encoded file reference."""
    if not raw:
        return ""
    try:
        refs = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return ""
    if not refs:
        return ""
    ref = refs[0]
    encoded = ref[len("file://"):] if ref.startswith("file://") else ref
    try:
        decoded = json.loads(urllib.parse.unquote(encoded))
        source = decoded.get("source", "")
    except (ValueError, TypeError):
        source = ""
    match = re.search(r"attachment:[0-9a-f-]+:(.+)$", source)
    return match.group(1) if match else ""


def extract_attachment(raw):
    """Return (attachment_id, filename) from Notion's file reference."""
    if not raw:
        return "", ""
    try:
        refs = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return "", ""
    if not refs:
        return "", ""
    ref = refs[0]
    encoded = ref[len("file://"):] if ref.startswith("file://") else ref
    try:
        decoded = json.loads(urllib.parse.unquote(encoded))
        source = decoded.get("source", "")
    except (ValueError, TypeError):
        source = ""
    match = re.search(r"attachment:([0-9a-f-]+):(.+)$", source)
    return (match.group(1), match.group(2)) if match else ("", "")


def slugify(name):
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text or "member"


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def resolve_images(notion_rows, csv_rows):
    """Pick each member's image file and list photos that need downloading."""
    manifest = load_json(MANIFEST_PATH, {})
    previous = {}
    if CSV_PATH.exists():
        with open(CSV_PATH, newline="", encoding="utf-8-sig") as f:
            previous = {r["name"]: r.get("image", "") for r in csv.DictReader(f)}

    pending = []
    for src, out in zip(notion_rows, csv_rows):
        page = (src.get("url") or "").strip()
        attachment, notion_fn = extract_attachment(src.get("image"))
        if not attachment:
            # No photo in Notion: keep whatever the site already uses.
            out["image"] = previous.get(out["name"], "") or out["image"]
            continue
        ext = Path(notion_fn).suffix.lower() or ".jpeg"
        entry = manifest.get(page) if page else None
        prev_file = previous.get(out["name"], "")

        if entry and (IMAGES_DIR / entry["file"]).exists():
            if entry.get("attachment") == attachment:
                out["image"] = entry["file"]
                continue
            # Photo replaced in Notion: download under the same name stem.
            target = Path(entry["file"]).stem + ext
            out["image"] = entry["file"]  # keep old photo until download lands
        elif prev_file and (IMAGES_DIR / prev_file).exists():
            # Seed: photo already on the site from before tracking existed.
            out["image"] = prev_file
            if page:
                manifest[page] = {"file": prev_file, "attachment": attachment}
            continue
        elif notion_fn and (IMAGES_DIR / notion_fn).exists() and page not in manifest:
            out["image"] = notion_fn
            if page:
                manifest[page] = {"file": notion_fn, "attachment": attachment}
            continue
        else:
            target = slugify(out["name"]) + ext
            out["image"] = target

        pending.append({
            "name": out["name"], "page_url": page,
            "file": target, "attachment": attachment,
        })

    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
        f.write("\n")
    with open(PENDING_PATH, "w", encoding="utf-8") as f:
        json.dump(pending, f, indent=2)
    return pending


def fetch_images(urls_path):
    """Download pending photos. urls.json maps Notion page URL -> signed URL."""
    urls = load_json(urls_path, {})
    pending = load_json(PENDING_PATH, [])
    manifest = load_json(MANIFEST_PATH, {})
    failed = []
    for item in pending:
        signed = urls.get(item["page_url"])
        if not signed:
            failed.append(item["name"] + " (no download URL given)")
            continue
        dest = IMAGES_DIR / item["file"]
        tmp = dest.with_suffix(dest.suffix + ".part")
        result = subprocess.run(
            ["curl", "-sSfL", "--retry", "3", "-o", str(tmp), signed],
            capture_output=True, text=True,
        )
        if result.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 1000:
            tmp.unlink(missing_ok=True)
            failed.append(f"{item['name']} ({result.stderr.strip() or 'empty file'})")
            continue
        tmp.replace(dest)
        manifest[item["page_url"]] = {"file": item["file"], "attachment": item["attachment"]}
        print(f"Downloaded photo for {item['name']} -> images/{item['file']}")

    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
        f.write("\n")

    # Point members.csv at the downloaded files.
    if CSV_PATH.exists():
        with open(CSV_PATH, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        files = {i["name"]: i["file"] for i in pending
                 if (IMAGES_DIR / i["file"]).exists()}
        for r in rows:
            if r["name"] in files:
                r["image"] = files[r["name"]]
        with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
            writer.writeheader()
            writer.writerows(rows)

    if failed:
        print("WARNING: could not download photos for:")
        for name in failed:
            print(f"  - {name}")
        sys.exit(2)


BR_RE = re.compile(r"<br\s*/?>", re.I)
TAG_RE = re.compile(r"<[^>]+>")


def strip_html(text):
    """Drop Notion line-break / markup leftovers from plain-text fields."""
    text = BR_RE.sub(" ", text or "")
    text = TAG_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_url(url):
    """Return a usable https URL, or empty if placeholder / invalid."""
    url = (url or "").strip()
    if not url or url.lower() in ("#", "https://", "http://"):
        return ""
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url.lstrip("/")
    return url


def clean_link_fields(out):
    """Drop link pairs unless both name and a real URL are present."""
    for i in range(1, 7):
        name = (out.get(f"link{i}_name") or "").strip()
        url = normalize_url(out.get(f"link{i}_url"))
        if not (name and url):
            out[f"link{i}_name"] = ""
            out[f"link{i}_url"] = ""
        else:
            out[f"link{i}_name"] = name
            out[f"link{i}_url"] = url


def is_checked(value):
    """Notion checkboxes export as "__YES__"/"__NO__" (or a bool)."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("__yes__", "yes", "true", "1")


def notion_row_to_csv_row(row):
    out = {k: "" for k in FIELDNAMES}
    out["name"] = strip_html(row.get("Name"))
    out["title"] = strip_html(row.get("title"))
    out["bio"] = strip_html(row.get("bio MAX 180 CHARS"))
    out["color"] = (row.get("color") or "").strip()
    out["join_date"] = (row.get("date:join_date:start") or "").strip()
    out["image"] = extract_image_filename(row.get("image"))

    for i in range(1, 7):
        out[f"link{i}_name"] = (row.get(f"link{i}_name") or "").strip()
        out[f"link{i}_url"] = (row.get(f"link{i}_url") or "").strip()

    profile, hd_type = parse_hd_type(row.get("HD Type"))
    out["hd_profile"] = profile
    out["hd_type"] = hd_type
    out["hide_from_site"] = "yes" if is_checked(row.get("Hide from site")) else ""

    clean_link_fields(out)
    return out


def sync(export_path):
    with open(export_path, encoding="utf-8") as f:
        payload = json.load(f)

    if isinstance(payload, dict) and "results" in payload:
        notion_rows = payload["results"]
    else:
        notion_rows = payload

    # Preserve Notion view row order (manual drag or view sort).
    notion_rows = [r for r in notion_rows if (r.get("Name") or "").strip()]
    csv_rows = [notion_row_to_csv_row(r) for r in notion_rows]
    pending = resolve_images(notion_rows, csv_rows)
    pending_names = {p["name"] for p in pending}
    long_bios = [(r["name"], len(r["bio"])) for r in csv_rows
                 if len(r["bio"]) > 180 and not r["hide_from_site"]]

    missing_images = [
        r["name"] for r in csv_rows
        if r["image"] and not (IMAGES_DIR / r["image"]).exists()
        and r["name"] not in pending_names
    ]

    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(csv_rows)

    hidden = [r["name"] for r in csv_rows if r["hide_from_site"]]
    print(f"Synced {len(csv_rows)} member(s) from Notion into {CSV_PATH}")
    if hidden:
        print(f"Hidden from site ({len(hidden)}): {', '.join(hidden)}")
    if missing_images:
        print("WARNING: these members reference images not found in images/:")
        for name in missing_images:
            print(f"  - {name}")
    if pending:
        print(f"PHOTOS TO DOWNLOAD ({len(pending)}), listed in {PENDING_PATH.name}:")
        for p in pending:
            print(f"  - {p['name']} -> images/{p['file']}  ({p['page_url']})")
        print("Get signed URLs (notion-fetch include_file_urls), then run:")
        print("  python3 sync_notion.py --fetch-images <urls.json>")
    if long_bios:
        print("NOTE: bios over 180 characters:")
        for name, n in long_bios:
            print(f"  - {name}: {n} chars")
    print("Now run: python3 build.py")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fetch-images":
        fetch_images(sys.argv[2])
        sys.exit(0)
    if len(sys.argv) != 2:
        print("Usage: python3 sync_notion.py <notion_export.json>")
        print("       python3 sync_notion.py -   # read JSON from stdin")
        print("       python3 sync_notion.py --fetch-images <urls.json>")
        sys.exit(1)
    if sys.argv[1] == "-":
        payload = json.load(sys.stdin)
        export_path = HERE / ".notion_export.json"
        with open(export_path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        sync(export_path)
    else:
        sync(sys.argv[1])
