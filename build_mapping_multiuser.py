"""
build_mapping_multiuser.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Auto-discovers user clip directories and builds mapping.csv for the ISL
Annotation Tool.  No manual path maintenance needed — just run it whenever
new users or clip batches appear.

Structure expected on disk:
    COLLECTED_BASE/
        ISL_DATA_USER001/
            All_clips_001/          <-- auto-discovered
                Word__session1__clip000.mp4
                ...
        ISL_DATA_USER002/
            All_clips_002/
                ...
        ...

Usage:
    python build_mapping_multiuser.py              # normal run
    python build_mapping_multiuser.py --no-probe   # skip ffprobe (fast, no corrupt-file check)
"""

import re
import csv
import sys
import subprocess
from pathlib import Path

# ────────────────── CONFIGURATION ──────────────────

# Reference folder — MUST match REFERENCE_DIR in app_3.py
REF_DIR = Path(r"/home/antpc/Desktop/5000_RTH_Videos (Copy)")

# Base directory that contains ISL_DATA_USER### folders
COLLECTED_BASE = Path(r"/mnt/9a528fe4-4fe8-4dff-9a0c-8b1a3cf3d7ba")

# Minimum file size to accept (skip 0-byte / truncated files)
MIN_VIDEO_SIZE = 1024  # 1 KB

VIDEO_EXTS = {".mp4", ".mpg", ".mov", ".mkv", ".avi", ".webm"}
OUT_CSV = Path(__file__).parent / "mapping.csv"

# ────────────────── AUTO-DISCOVERY ──────────────────

def discover_users() -> dict[str, list[Path]]:
    """
    Scan COLLECTED_BASE for ISL_DATA_USER### directories and locate
    the 'All_clips_*' folder inside each one.  Returns a dict like:
        {"001": [Path(".../All_clips_001")], "002": [...], ...}
    """
    user_dirs: dict[str, list[Path]] = {}
    pattern = re.compile(r"^ISL_DATA_USER(\d{3})$")

    for entry in sorted(COLLECTED_BASE.iterdir()):
        m = pattern.match(entry.name)
        if not m or not entry.is_dir():
            continue

        user_id = m.group(1)

        # Find All_clips_* directories inside
        clip_roots = sorted(entry.glob("All_clips_*"))
        clip_roots = [d for d in clip_roots if d.is_dir()]

        if not clip_roots:
            print(f"⚠️  user{user_id}: no All_clips_* directory found in {entry}")
            continue

        user_dirs[user_id] = clip_roots
        for cr in clip_roots:
            print(f"  ✓ user{user_id}: {cr}")

    return user_dirs


# ────────────────── WORD EXTRACTION ──────────────────

def normalize_word(s: str) -> str:
    return s.strip().lower()


def word_from_reference(ref_file: Path) -> str:
    return normalize_word(ref_file.stem)


def word_from_collected_filename(filename: str) -> str:
    """
    Extract the sign-language word from a clip filename.

    All collected clips follow the pattern:
        Word__session123__clip001.mp4   →  word

    The stem is lowercased first, then we grab all leading letters
    before the first '__' or digit.
    """
    stem = Path(filename).stem.lower()

    # Primary: Word__session...  →  word
    m = re.match(r"([a-z]+)__", stem)
    if m:
        return m.group(1)

    # Fallback: leading alphabetic run (covers edge-case filenames)
    m = re.match(r"([a-z]+)", stem)
    return m.group(1) if m else ""


# ────────────────── VALIDATION ──────────────────

def is_valid_video(vid: Path, use_ffprobe: bool = True) -> bool:
    """Return True if the file looks like a valid video."""
    try:
        if vid.stat().st_size < MIN_VIDEO_SIZE:
            return False
    except OSError:
        return False

    if not use_ffprobe:
        return True

    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=codec_name",
                "-of", "default=nw=1:nk=1",
                str(vid),
            ],
            capture_output=True,
            timeout=10,
        )
        return result.returncode == 0 and result.stdout.strip() != b""
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False


# ────────────────── MAIN ──────────────────

def main():
    use_ffprobe = "--no-probe" not in sys.argv

    if not use_ffprobe:
        print("⚡ Running in fast mode (--no-probe): skipping ffprobe validation\n")

    # --- Reference lookup ---
    if not REF_DIR.exists():
        raise RuntimeError(f"Reference directory not found: {REF_DIR}")

    ref_lookup: dict[str, str] = {}
    for f in REF_DIR.iterdir():
        if f.is_file() and f.suffix.lower() in VIDEO_EXTS:
            w = word_from_reference(f)
            ref_lookup[w] = str(f)

    if not ref_lookup:
        raise RuntimeError(f"No reference videos found in: {REF_DIR}")

    print(f"Reference words loaded: {len(ref_lookup)}\n")

    # --- Discover user directories ---
    print("Discovering user directories …")
    user_dirs = discover_users()

    if not user_dirs:
        raise RuntimeError(
            f"No ISL_DATA_USER*/All_clips_* directories found under {COLLECTED_BASE}"
        )
    print(f"\nUsers discovered: {len(user_dirs)}\n")

    # --- Scan clips ---
    rows: list[list[str]] = []
    skipped_no_word = 0
    skipped_no_ref = 0
    skipped_corrupt = 0
    total_collected = 0
    seen_paths: set[Path] = set()
    per_user_counts: dict[str, int] = {}

    for user_id, roots in sorted(user_dirs.items()):
        user_count = 0
        for root in roots:
            for vid in root.rglob("*"):
                if not vid.is_file() or vid.suffix.lower() not in VIDEO_EXTS:
                    continue

                # Deduplicate (symlinks, overlapping rglob results)
                real = vid.resolve()
                if real in seen_paths:
                    continue
                seen_paths.add(real)

                total_collected += 1

                w = word_from_collected_filename(vid.name)
                if not w:
                    skipped_no_word += 1
                    continue

                ref_path = ref_lookup.get(w)
                if not ref_path:
                    skipped_no_ref += 1
                    continue

                if not is_valid_video(vid, use_ffprobe):
                    skipped_corrupt += 1
                    print(f"  ✗ corrupt/empty: {vid}")
                    continue

                rows.append([w, ref_path, str(vid), user_id])
                user_count += 1

        per_user_counts[user_id] = user_count

    rows.sort(key=lambda r: (r[0], r[3], r[2]))

    # --- Write CSV ---
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["word", "reference_path", "collected_path", "user_id"])
        writer.writerows(rows)

    # --- Report ---
    print("\n====== SUMMARY ======")
    print(f"Reference words:    {len(ref_lookup)}")
    print(f"Users found:        {len(user_dirs)}")
    print(f"Videos scanned:     {total_collected}")
    print(f"Rows in mapping:    {len(rows)}")
    print(f"Skipped (no word):  {skipped_no_word}")
    print(f"Skipped (no ref):   {skipped_no_ref}")
    print(f"Skipped (corrupt):  {skipped_corrupt}")
    print("─" * 40)
    print("Per-user breakdown:")
    for uid, cnt in sorted(per_user_counts.items()):
        print(f"  user{uid}: {cnt:>6} clips")
    print("=====================\n")
    print(f"Mapping written to: {OUT_CSV}")
    print("Next: restart the app (clear videos table first if it was already loaded).")


if __name__ == "__main__":
    main()
