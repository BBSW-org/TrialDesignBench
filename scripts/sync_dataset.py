# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "huggingface-hub",
#     "openpyxl",
#     "pandas",
#     "pyarrow",
# ]
#
# [tool.uv]
# exclude-newer = "7 days"
# ///
r"""Sync the TrialDesignBench source dataset from Google Sheets to Hugging Face.

Pulls the master Google Sheet, downloads the protocol and SAP PDFs it links
to, and uploads the changes to the Hugging Face dataset
`trialdesignbench/source`. The constants below this docstring set the sheet
ID and tab, the Hugging Face repo, and the output paths.

Steps:

1. Download the sheet as CSV. If the file is an uploaded .xlsx rather than a
   native Google Sheet, download it and convert it with openpyxl.
2. Report rows whose `#` is not yet in `data/tdr.parquet`, then overwrite
   `data/tdr.parquet` with the full sheet.
3. For every row with a linked PDF missing on disk, download
   `Study Protocol Link` to `protocol.pdf` and `Protocol+SAP / SAP Link` to
   `sap.pdf` under `documents/<slug>/`. `<slug>` is the last two path
   segments of `Paper Link` joined by `_`, so
   `https://doi.org/10.1056/nejmoa2511478` becomes `10.1056_nejmoa2511478`.
   Rows without links or a usable `Paper Link` are skipped. A failed download
   writes `protocol.error.txt` or `sap.error.txt` instead.
4. Upload `tdr.parquet` and the new PDFs with `hf upload`. Above 200 files,
   upload the whole data directory with `hf upload-large-folder`.

Data directory layout:

    <data_dir>/
      data/
        tdr.parquet           Latest sheet content (Snappy compressed)
      documents/
        <slug>/
          protocol.pdf
          sap.pdf
          protocol.error.txt  Written only after a failed download
          sap.error.txt       Written only after a failed download

Setup:

1. Share the Google Sheet as "Anyone with the link: Viewer".
2. Log in to Hugging Face with a write token from
   https://huggingface.co/settings/tokens:

       uvx --from huggingface-hub hf auth login

Usage (`uv run` installs the dependencies declared at the top of this file):

    # Preview the diff without writing anything
    uv run scripts/sync_dataset.py \
        --data-dir /path/to/source \
        --dry-run

    # Update tdr.parquet and download PDFs, but do not upload
    uv run scripts/sync_dataset.py \
        --data-dir /path/to/source \
        --no-upload

    # Full sync
    uv run scripts/sync_dataset.py \
        --data-dir /path/to/source

`--data-dir` defaults to the directory containing this script.

Notes:

- The sheet is the source of truth for `tdr.parquet`: edits propagate and
  deleted rows drop out. PDFs are never deleted, locally or on Hugging Face;
  remove them by hand if needed.
- Existing PDFs are never downloaded again; delete one to force a refresh.
  Failed downloads are retried on the next run, but a stale `*.error.txt`
  stays in place after a later success.
- `HTTP 403` is common for paywalled publisher links such as NEJM.
"""

from __future__ import annotations

import argparse
import csv
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

SHEET_ID = "1Vb6U9Jzigtg5hLcn4R_5REW_G84cNVk6"
SHEET_GID = "0"
SHEET_CSV_URL = (
    f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export"
    f"?format=csv&gid={SHEET_GID}"
)
# Fallback for uploaded .xlsx files (htmlview URLs): download raw bytes and
# convert to CSV with openpyxl.
SHEET_XLSX_URL = f"https://docs.google.com/uc?export=download&id={SHEET_ID}"
SHEET_TAB_INDEX = 0  # 0 = first sheet; change if data is on another tab

# Data layout overridden by --data-dir. Defaults to the script directory so a
# standalone `source/` checkout works without flags.
ROOT = Path(__file__).parent
PARQUET_PATH = ROOT / "data" / "tdr.parquet"
DOCS_DIR = ROOT / "documents"
HF_REPO = "trialdesignbench/source"


def _set_data_dir(data_dir: Path) -> None:
    """Updates module paths to point at `data_dir`."""
    global ROOT, PARQUET_PATH, DOCS_DIR
    ROOT = data_dir.resolve()
    PARQUET_PATH = ROOT / "data" / "tdr.parquet"
    DOCS_DIR = ROOT / "documents"


UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
TIMEOUT = 60
RETRIES = 2


def fetch_sheet_csv() -> str:
    """Fetches the sheet as CSV, falling back to `.xlsx` conversion on HTTP 400."""
    try:
        req = urllib.request.Request(SHEET_CSV_URL, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            final_url = resp.geturl()
            if "accounts.google.com" in final_url or "ServiceLogin" in final_url:
                raise RuntimeError(
                    "Google Sheet is not publicly shared; "
                    "enable 'Anyone with the link: Viewer'."
                )
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        if e.code != 400:
            raise
        print("CSV export returned 400; falling back to .xlsx download.")
        return _fetch_xlsx_as_csv()


def _fetch_xlsx_as_csv() -> str:
    try:
        from openpyxl import load_workbook
    except ImportError as e:
        msg = (
            "openpyxl is required to read uploaded .xlsx Drive files. "
            "Run this script with `uv run` to install its dependencies."
        )
        raise RuntimeError(msg) from e

    import io

    req = urllib.request.Request(SHEET_XLSX_URL, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        final_url = resp.geturl()
        if "accounts.google.com" in final_url or "ServiceLogin" in final_url:
            raise RuntimeError(
                "File is not publicly shared; enable 'Anyone with the link: Viewer'."
            )
        data = resp.read()

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb.worksheets[SHEET_TAB_INDEX]

    def _fmt(v: object) -> str:
        if v is None:
            return ""
        # openpyxl returns integer cells as floats (1.0, 2.0, ...); convert
        # whole numbers back to int so "#", "Year", and "PMID" format cleanly.
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        return str(v)

    buf = io.StringIO()
    writer = csv.writer(buf)
    for row in ws.iter_rows(values_only=True):
        writer.writerow([_fmt(v) for v in row])
    return buf.getvalue()


def read_existing_ids() -> set[str]:
    if not PARQUET_PATH.exists():
        return set()
    import pandas as pd

    df = pd.read_parquet(PARQUET_PATH, columns=["#"])
    out: set[str] = set()
    for v in df["#"].dropna():
        # Normalize whole floats ("1.0") to "1" so diffs match sheet rows.
        if isinstance(v, float) and v.is_integer():
            out.add(str(int(v)))
        else:
            s = str(v).strip()
            if s:
                out.add(s)
    return out


def write_parquet(csv_text: str) -> None:
    import io

    import pandas as pd

    df = pd.read_csv(io.StringIO(csv_text))
    PARQUET_PATH.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(PARQUET_PATH, index=False, compression="snappy")


def parse_rows(csv_text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(csv_text.splitlines())
    return [row for row in reader if (row.get("#") or "").strip().isdigit()]


def download_pdf(url: str, dest: Path) -> tuple[bool, str]:
    if dest.exists() and dest.stat().st_size > 0:
        return True, "exists"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    last_err = ""
    for attempt in range(RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                data = resp.read()
            dest.write_bytes(data)
            return True, f"ok ({len(data)} bytes)"
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError) as e:
            last_err = f"network: {e}"
        except Exception as e:  # noqa: BLE001
            last_err = f"error: {e}"
        time.sleep(1 + attempt)
    return False, last_err


def paper_link_slug(link: str) -> str:
    """Returns the last two path segments of `link` joined with `_`.

    For example, `https://doi.org/10.1056/nejmoa2511478` becomes
    `10.1056_nejmoa2511478`.
    """
    path = urlparse((link or "").strip()).path.strip("/")
    parts = [p for p in path.split("/") if p]
    return "_".join(parts[-2:]) if len(parts) >= 2 else ""


def _row_missing_pdfs(row: dict[str, str]) -> bool:
    """Checks whether `row` has a valid slug and at least one missing PDF."""
    slug = paper_link_slug(row.get("Paper Link") or "")
    if not slug:
        return False
    protocol = (row.get("Study Protocol Link") or "").strip()
    sap = (row.get("Protocol+SAP / SAP Link") or "").strip()
    if not protocol and not sap:
        return False
    row_dir = DOCS_DIR / slug
    if protocol and not (row_dir / "protocol.pdf").exists():
        return True
    return bool(sap and not (row_dir / "sap.pdf").exists())


def download_for_row(row: dict[str, str]) -> list[Path]:
    num = (row.get("#") or "").strip()
    slug = paper_link_slug(row.get("Paper Link") or "")
    protocol = (row.get("Study Protocol Link") or "").strip()
    sap = (row.get("Protocol+SAP / SAP Link") or "").strip()
    if not protocol and not sap:
        print(f"[{num}] skip: no links")
        return []
    if not slug:
        print(f"[{num}] skip: no usable Paper Link for folder name")
        return []

    row_dir = DOCS_DIR / slug
    row_dir.mkdir(parents=True, exist_ok=True)
    new_files: list[Path] = []

    if protocol:
        dest = row_dir / "protocol.pdf"
        existed = dest.exists()
        ok, msg = download_pdf(protocol, dest)
        print(f"[{num}/{slug}] protocol: {msg}")
        if ok and not existed:
            new_files.append(dest)
        elif not ok:
            (row_dir / "protocol.error.txt").write_text(
                f"{protocol}\n{msg}\n", encoding="utf-8"
            )

    if sap:
        dest = row_dir / "sap.pdf"
        existed = dest.exists()
        ok, msg = download_pdf(sap, dest)
        print(f"[{num}/{slug}] sap: {msg}")
        if ok and not existed:
            new_files.append(dest)
        elif not ok:
            (row_dir / "sap.error.txt").write_text(f"{sap}\n{msg}\n", encoding="utf-8")

    return new_files


def _hf_cli() -> str:
    # Resolve `hf` even when PATH omits the active virtual environment
    # (for example, in a noninteractive shell).
    import shutil

    found = shutil.which("hf")
    if found:
        return found
    candidate = Path(sys.executable).parent / "hf"
    if candidate.exists():
        return str(candidate)
    raise RuntimeError(
        "`hf` CLI not found. Run this script with `uv run` to install its dependencies."
    )


def hf_upload(paths: list[Path]) -> None:
    if not paths:
        print("No files to upload.")
        return
    rels = [str(p.relative_to(ROOT)) for p in paths]
    print(f"Uploading {len(rels)} files to {HF_REPO} ...")
    hf = _hf_cli()
    # Use `hf upload` for small batches and `upload-large-folder` above 200 files.
    if len(rels) > 200:
        cmd = [
            hf,
            "upload-large-folder",
            HF_REPO,
            str(ROOT),
            "--repo-type=dataset",
            "--num-workers=4",
        ]
        subprocess.run(cmd, check=True)
        return
    for rel in rels:
        cmd = [hf, "upload", HF_REPO, rel, rel, "--repo-type=dataset"]
        subprocess.run(cmd, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--no-upload", action="store_true", help="Skip HF upload.")
    parser.add_argument(
        "--dry-run", action="store_true", help="Show diff only, no downloads or upload."
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help=(
            "Directory containing data/ and documents/. "
            "Defaults to the script directory."
        ),
    )
    args = parser.parse_args()

    if args.data_dir:
        _set_data_dir(Path(args.data_dir))
    print(f"Data directory: {ROOT}")

    print(f"Fetching sheet ({SHEET_ID}, gid={SHEET_GID}) ...")
    csv_text = fetch_sheet_csv()
    new_rows_all = parse_rows(csv_text)
    print(f"Sheet has {len(new_rows_all)} data rows.")

    existing_ids = read_existing_ids()
    print(f"Local parquet has {len(existing_ids)} rows.")

    new_in_sheet = [
        r for r in new_rows_all if (r.get("#") or "").strip() not in existing_ids
    ]
    rows_needing_pdfs = [r for r in new_rows_all if _row_missing_pdfs(r)]
    print(f"New rows in sheet (vs parquet #): {len(new_in_sheet)}")
    print(f"Rows missing PDFs on disk: {len(rows_needing_pdfs)}")
    for r in rows_needing_pdfs[:20]:
        print(f"  - #{r.get('#')}: {(r.get('Paper Title') or '')[:80]}")
    if len(rows_needing_pdfs) > 20:
        print(f"  ... and {len(rows_needing_pdfs) - 20} more")

    if args.dry_run:
        return

    write_parquet(csv_text)
    print(f"Wrote {PARQUET_PATH}")

    DOCS_DIR.mkdir(exist_ok=True)
    new_pdfs: list[Path] = []
    for row in rows_needing_pdfs:
        new_pdfs.extend(download_for_row(row))

    print(f"Downloaded {len(new_pdfs)} new PDFs.")

    if args.no_upload:
        return

    hf_upload([PARQUET_PATH, *new_pdfs])
    print("Done.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nAborted.")
        sys.exit(130)
