"""Just-in-time open-access flagship-journal visual benchmark hunt for medfig-medai4s."""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, UnidentifiedImageError

FLAGSHIP_JOURNALS = [
    "Nature",
    "Nat Med",
    "Cell",
    "Nat Biotechnol",
    "Nat Biomed Eng",
    "Nat Genet",
    "Nat Aging",
    "Nat Cancer",
    "Cancer Cell",
    "Cell Syst",
    "Lancet Digit Health",
]
EUROPE_PMC_SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
NCBI_EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
USER_AGENT = "medfig-medai4s-jit-benchmark/1.0 (open-access figure benchmarking)"
HTTP_TIMEOUT_SECONDS = 15
SUPPLEMENTARY_FIG_RE = re.compile(
    r"\b(extended\s+data|supplementary|supplemental|supplement)\b|\bfig(?:ure)?\.?\s*s\d+\b",
    re.IGNORECASE,
)
GITHUB_RE = re.compile(r"https?://(?:www\.)?github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", re.IGNORECASE)
ZENODO_RE = re.compile(
    r"(?:https?://(?:www\.)?zenodo\.org/(?:records?|record)/\d+|10\.5281/zenodo\.\d+)",
    re.IGNORECASE,
)


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        cleaned = item.strip().rstrip(".,;)")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _resolve_for_guard(path: Path) -> Path:
    try:
        return path.expanduser().resolve(strict=False)
    except Exception:
        return path.absolute()


def forbidden_output_reason(out_dir: Path) -> str | None:
    raw = str(out_dir)
    resolved = _resolve_for_guard(out_dir)
    if re.match(r"^[cC]:", raw) or re.match(r"^/[cC](/|$)", raw) or resolved.drive.lower() == "c:":
        return f"output directory is on forbidden drive C: {resolved}"
    for candidate in [resolved, *resolved.parents]:
        if (candidate / ".git").exists():
            return f"output directory lies inside a Git repository at {candidate}"
    return None


def build_europe_pmc_query(user_query: str, year: int) -> str:
    journal_clause = " OR ".join(f'JOURNAL:"{journal}"' for journal in FLAGSHIP_JOURNALS)
    return f"({user_query}) AND OPEN_ACCESS:y AND PUB_YEAR:{year} AND ({journal_clause})"


def fetch_bytes(url: str, timeout: int = HTTP_TIMEOUT_SECONDS) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()


def search_europe_pmc(query: str, perspective: str, year: int, max_figures: int) -> tuple[list[dict[str, Any]], list[str]]:
    del perspective
    params = {
        "query": build_europe_pmc_query(query, year),
        "format": "json",
        "resultType": "core",
        "pageSize": str(min(100, max(10, max_figures * 3))),
    }
    url = EUROPE_PMC_SEARCH + "?" + urllib.parse.urlencode(params)
    try:
        payload = json.loads(fetch_bytes(url).decode("utf-8"))
    except Exception as exc:
        return [], [f"Europe PMC search failed: {exc}"]
    results = payload.get("resultList", {}).get("result", [])
    papers: list[dict[str, Any]] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        pmcid = item.get("pmcid") or ""
        if not _nonempty(pmcid):
            continue
        journal_info = item.get("journalInfo") if isinstance(item.get("journalInfo"), dict) else {}
        journal = ""
        if isinstance(journal_info.get("journal"), dict):
            journal = journal_info["journal"].get("medlineAbbreviation") or journal_info["journal"].get("title") or ""
        journal = journal or item.get("journalTitle") or item.get("journalAbbreviation") or ""
        try:
            pub_year = int(item.get("pubYear") or item.get("firstPublicationDate", "")[:4] or year)
        except Exception:
            pub_year = year
        papers.append(
            {
                "pmcid": pmcid.strip(),
                "pmid": str(item.get("pmid") or (item.get("id") if item.get("source") == "MED" else "") or ""),
                "doi": item.get("doi") or "",
                "title": item.get("title") or "",
                "journal": journal,
                "year": pub_year,
            }
        )
    return papers, []


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _iter_local(root: ET.Element, name: str):
    for elem in root.iter():
        if _local_name(elem.tag) == name:
            yield elem


def _first_text(root: ET.Element, name: str) -> str:
    for elem in _iter_local(root, name):
        text = _collapse_ws(" ".join(elem.itertext()))
        if text:
            return text
    return ""


def _xlink_href(elem: ET.Element) -> str:
    return elem.attrib.get("{http://www.w3.org/1999/xlink}href") or elem.attrib.get("href") or ""


def _compact_license(license_text: str, license_href: str, fallback: str = "") -> str:
    combined = f"{license_href} {license_text}".lower()
    if "creativecommons.org/licenses/by/4.0" in combined or "cc by 4.0" in combined:
        return "CC BY 4.0"
    if "creativecommons.org/licenses/by-sa/4.0" in combined or "cc by-sa 4.0" in combined:
        return "CC BY-SA 4.0"
    if "creativecommons.org/licenses/by-nc/4.0" in combined or "cc by-nc 4.0" in combined:
        return "CC BY-NC 4.0"
    if "creativecommons.org/licenses/by-nc-nd/4.0" in combined or "cc by-nc-nd 4.0" in combined:
        return "CC BY-NC-ND 4.0"
    if "creativecommons.org/licenses/by-nc-sa/4.0" in combined or "cc by-nc-sa 4.0" in combined:
        return "CC BY-NC-SA 4.0"
    if "creativecommons.org/publicdomain/zero" in combined or "cc0" in combined:
        return "CC0"
    compact = _collapse_ws(license_text or license_href or fallback)
    return compact[:140].rstrip() + ("…" if len(compact) > 140 else "")


def parse_pmc_xml(xml_bytes: bytes, seed: dict[str, Any]) -> dict[str, Any]:
    xml_text = xml_bytes.decode("utf-8", errors="replace")
    root = ET.fromstring(xml_bytes)
    record = dict(seed)
    for elem in _iter_local(root, "article-id"):
        id_type = elem.attrib.get("pub-id-type", "").lower()
        value = _collapse_ws(" ".join(elem.itertext()))
        if id_type == "pmid" and value:
            record["pmid"] = value
        elif id_type == "doi" and value:
            record["doi"] = value

    license_text = ""
    license_href = ""
    for elem in _iter_local(root, "license"):
        license_text = _collapse_ws(" ".join(elem.itertext()))
        license_href = _xlink_href(elem)
        if license_text or license_href:
            break
    record["license"] = _compact_license(license_text, license_href, record.get("license", ""))

    github = GITHUB_RE.findall(xml_text)
    zenodo = ZENODO_RE.findall(xml_text)
    record["github_repos"] = _dedupe(github)
    record["zenodo_repos"] = _dedupe(zenodo)

    figures: list[dict[str, Any]] = []
    for fig in _iter_local(root, "fig"):
        label = ""
        caption = ""
        for child in fig.iter():
            lname = _local_name(child.tag)
            if lname == "label" and not label:
                label = _collapse_ws(" ".join(child.itertext()))
            elif lname == "caption" and not caption:
                caption = _collapse_ws(" ".join(child.itertext()))
        fig_attributes = " ".join(fig.attrib.values())
        combined = f"{label} {caption} {fig_attributes}"
        if SUPPLEMENTARY_FIG_RE.search(combined):
            continue
        href = ""
        for child in fig.iter():
            if _local_name(child.tag) in {"graphic", "inline-graphic"}:
                href = _xlink_href(child)
                if href:
                    break
        if not label:
            label = f"Figure {len(figures) + 1}"
        figures.append({"label": label, "caption": caption, "href": href})
    record["figures"] = figures
    return record


def fetch_pmc_records(query: str, perspective: str, year: int, max_figures: int) -> tuple[list[dict[str, Any]], list[str]]:
    papers, errors = search_europe_pmc(query, perspective, year, max_figures)
    flattened: list[dict[str, Any]] = []
    for paper in papers:
        if len(flattened) >= max_figures:
            break
        params = urllib.parse.urlencode({"db": "pmc", "id": paper["pmcid"], "retmode": "xml"})
        url = f"{NCBI_EFETCH}?{params}"
        try:
            parsed = parse_pmc_xml(fetch_bytes(url), paper)
        except Exception as exc:
            errors.append(f"PMC XML retrieval failed for {paper.get('pmcid', 'unknown')}: {exc}")
            continue
        for fig in parsed.get("figures", []):
            if len(flattened) >= max_figures:
                break
            if not fig.get("href"):
                continue
            rec = {
                "pmcid": parsed.get("pmcid", ""),
                "pmid": parsed.get("pmid", ""),
                "doi": parsed.get("doi", ""),
                "title": parsed.get("title", ""),
                "journal": parsed.get("journal", ""),
                "year": parsed.get("year", year),
                "license": parsed.get("license", ""),
                "github_repos": parsed.get("github_repos", []),
                "zenodo_repos": parsed.get("zenodo_repos", []),
                "figure_label": fig.get("label", ""),
                "caption": fig.get("caption", ""),
                "graphic_href": fig.get("href", ""),
                "stem": stem_from_href(fig.get("href", ""), parsed.get("doi", ""), fig.get("label", "")),
                "perspective": perspective,
                "local_png_path": None,
                "width_px": None,
                "height_px": None,
            }
            flattened.append(rec)
    return flattened[:max_figures], errors


def stem_from_href(href: str, doi: str, label: str) -> str:
    stem = href.rsplit("/", 1)[-1].split("?", 1)[0]
    stem = re.sub(r"\.(?:png|jpe?g|webp|gif|tiff?)$", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("_")
    if stem:
        return stem
    doi_tail = doi.rsplit("/", 1)[-1] if doi else "unknown_article"
    doi_stem = re.sub(r"[^A-Za-z0-9]+", "_", doi_tail).strip("_") or "unknown_article"
    label_stem = re.sub(r"[^A-Za-z0-9]+", "", label) or "Figure"
    return f"{doi_stem}_{label_stem}_HTML"


def _image_mode_for_png(img: Image.Image) -> Image.Image:
    if img.mode in {"RGB", "RGBA", "L", "LA"}:
        return img.copy()
    return img.convert("RGB")


def download_springer_figure(
    record: dict[str, Any],
    out_dir: Path,
    min_long_side_px: int,
) -> tuple[bool, list[str]]:
    doi = record.get("doi") or ""
    if not doi:
        return False, [f"{record.get('pmcid', 'unknown')} {record.get('figure_label', '')}: missing DOI"]
    doi_enc = urllib.parse.quote(doi, safe="")
    stem = record.get("stem") or stem_from_href(record.get("graphic_href", ""), doi, record.get("figure_label", ""))
    errors: list[str] = []
    for ext in (".png", ".webp", ".jpg"):
        url = (
            "https://media.springernature.com/full/springer-static/image/"
            f"art%3A{doi_enc}/MediaObjects/{stem}{ext}"
        )
        try:
            payload = fetch_bytes(url)
        except urllib.error.HTTPError as exc:
            errors.append(f"{record.get('pmcid')} {record.get('figure_label')}: HTTP {exc.code} for {url}")
            continue
        except Exception as exc:
            errors.append(f"{record.get('pmcid')} {record.get('figure_label')}: download failed for {url}: {exc}")
            continue
        try:
            with Image.open(io.BytesIO(payload)) as img:
                width, height = img.size
                if max(width, height) < min_long_side_px:
                    errors.append(
                        f"{record.get('pmcid')} {record.get('figure_label')}: image long side "
                        f"{max(width, height)} px < {min_long_side_px} px"
                    )
                    continue
                converted = _image_mode_for_png(img)
        except (UnidentifiedImageError, OSError) as exc:
            errors.append(f"{record.get('pmcid')} {record.get('figure_label')}: invalid image from {url}: {exc}")
            continue
        filename = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("_") + ".png"
        target = out_dir / filename
        converted.save(target, format="PNG")
        record["local_png_path"] = str(target)
        record["width_px"] = converted.width
        record["height_px"] = converted.height
        return True, errors
    return False, errors


def load_fixture_records(fixture_path: Path, perspective: str) -> list[dict[str, Any]]:
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    papers = payload.get("papers") if isinstance(payload, dict) else payload
    if not isinstance(papers, list):
        raise ValueError("offline fixture must be a list or an object containing a papers list")
    records: list[dict[str, Any]] = []
    for paper in papers:
        if not isinstance(paper, dict):
            continue
        figures = paper.get("figures", [])
        if not isinstance(figures, list):
            continue
        for fig in figures:
            if not isinstance(fig, dict):
                continue
            label = fig.get("label") or fig.get("figure_label") or ""
            caption = fig.get("caption") or ""
            if SUPPLEMENTARY_FIG_RE.search(f"{label} {caption}"):
                continue
            records.append(
                {
                    "pmcid": paper.get("pmcid", ""),
                    "pmid": paper.get("pmid", ""),
                    "doi": paper.get("doi", ""),
                    "title": paper.get("title", ""),
                    "journal": paper.get("journal", ""),
                    "year": paper.get("year", ""),
                    "license": paper.get("license", ""),
                    "github_repos": list(paper.get("github_repos", [])),
                    "zenodo_repos": list(paper.get("zenodo_repos", [])),
                    "figure_label": label,
                    "caption": caption,
                    "graphic_href": fig.get("href", ""),
                    "stem": fig.get("stem") or stem_from_href(fig.get("href", ""), paper.get("doi", ""), label),
                    "perspective": perspective,
                    "local_png_path": None,
                    "width_px": None,
                    "height_px": None,
                }
            )
    return records


def generate_synthetic_png(path: Path, index: int) -> tuple[int, int]:
    width, height = 1000, 600
    bg_colors = ["#F3F7FB", "#F4F8F7", "#FAF5F8", "#F3F6FA"]
    ink_colors = ["#4F88B7", "#3A8F85", "#7D4E7B", "#2F5D8A"]
    accent_colors = ["#D98A6C", "#E48D64", "#CF7967", "#C46B48"]
    bg = bg_colors[index % len(bg_colors)]
    ink = ink_colors[index % len(ink_colors)]
    accent = accent_colors[index % len(accent_colors)]
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, width, 34), fill="#33404D")
    draw.rectangle((36, 70, width - 36, height - 56), fill="#FFFFFF", outline="#CBD3DC", width=2)
    baseline = height - 116
    for i in range(14):
        x0 = 72 + i * 60
        bar_h = 70 + ((index * 41 + i * 29) % 180)
        draw.rounded_rectangle(
            (x0, baseline - bar_h, x0 + 32, baseline),
            radius=4,
            fill=ink if i % 4 else accent,
        )
    for row in range(5):
        y = 130 + row * 72
        draw.line((64, y, width - 64, y), fill="#E6EAEE", width=2)
    for i in range(8):
        cx = 126 + i * 106
        cy = 438 + ((index * 17 + i * 23) % 52) - 26
        draw.ellipse((cx - 7, cy - 7, cx + 7, cy + 7), fill=accent, outline="#1A1F24")
    draw.line((72, 486, width - 72, 486), fill="#5C6773", width=3)
    img.save(path, format="PNG")
    return width, height


def _md_escape(value: Any) -> str:
    text = "" if value is None else str(value)
    return _collapse_ws(text).replace("|", "\\|") or "—"


def write_moodboard(path: Path, records: list[dict[str, Any]], args: argparse.Namespace, mode: str) -> None:
    lines = [
        "# JIT Visual Benchmark Moodboard",
        "",
        f"- Query: `{args.query}`",
        f"- Perspective: `{args.perspective}`",
        f"- Year: `{args.year}`",
        f"- Mode: `{mode}`",
        f"- Figure count: `{len(records)}`",
        "",
        "## Summary",
        "",
        "| # | Figure | Journal | Year | PMCID | PMID | License | PNG | Dimensions |",
        "|---:|---|---|---:|---|---|---|---|---|",
    ]
    for idx, rec in enumerate(records, 1):
        png = Path(rec["local_png_path"]).name if rec.get("local_png_path") else "not downloaded"
        dims = (
            f"{rec['width_px']}x{rec['height_px']}"
            if rec.get("width_px") and rec.get("height_px")
            else "—"
        )
        lines.append(
            "| {idx} | {fig} | {journal} | {year} | {pmcid} | {pmid} | {license} | {png} | {dims} |".format(
                idx=idx,
                fig=_md_escape(rec.get("figure_label")),
                journal=_md_escape(rec.get("journal")),
                year=_md_escape(rec.get("year")),
                pmcid=_md_escape(rec.get("pmcid")),
                pmid=_md_escape(rec.get("pmid")),
                license=_md_escape(rec.get("license")),
                png=_md_escape(png),
                dims=_md_escape(dims),
            )
        )
    lines.extend(["", "## Figure Metadata Cards", ""])
    for idx, rec in enumerate(records, 1):
        github = ", ".join(rec.get("github_repos") or []) or "None detected"
        zenodo = ", ".join(rec.get("zenodo_repos") or []) or "None detected"
        dims = (
            f"{rec['width_px']} x {rec['height_px']} px"
            if rec.get("width_px") and rec.get("height_px")
            else "Not downloaded"
        )
        lines.extend(
            [
                f"### {idx}. {_md_escape(rec.get('figure_label'))} — {_md_escape(rec.get('journal'))}",
                "",
                f"- PMCID: {_md_escape(rec.get('pmcid'))}",
                f"- PMID: {_md_escape(rec.get('pmid'))}",
                f"- DOI: {_md_escape(rec.get('doi'))}",
                f"- Journal: {_md_escape(rec.get('journal'))}",
                f"- Year: {_md_escape(rec.get('year'))}",
                f"- License: {_md_escape(rec.get('license'))}",
                f"- GitHub repos: {_md_escape(github)}",
                f"- Zenodo repos: {_md_escape(zenodo)}",
                f"- Figure label: {_md_escape(rec.get('figure_label'))}",
                f"- Local PNG path: {_md_escape(rec.get('local_png_path') or 'Not downloaded')}",
                f"- Pixel dimensions: {_md_escape(dims)}",
                f"- Perspective: {_md_escape(rec.get('perspective'))}",
                f"- Caption: {_md_escape(rec.get('caption'))}",
                "",
            ]
        )
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8", newline="\n")


def write_manifest(
    path: Path,
    records: list[dict[str, Any]],
    args: argparse.Namespace,
    mode: str,
    errors: list[str],
) -> None:
    manifest = {
        "schema_version": 1,
        "query": args.query,
        "perspective": args.perspective,
        "year": args.year,
        "mode": mode,
        "download_enabled": not args.skip_download,
        "max_figures": args.max_figures,
        "min_long_side_px": args.min_long_side_px,
        "figure_count": len(records),
        "figures": records,
        "errors": errors,
    }
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Hunt just-in-time open-access flagship-journal benchmark figures for a visual perspective."
    )
    parser.add_argument("--query", required=True, help="Europe PMC topic query")
    parser.add_argument("--perspective", required=True, help="Visual narrative perspective label")
    parser.add_argument("--out", required=True, help="External output directory (never inside Git or on C:)")
    parser.add_argument("--year", type=int, default=2026, help="Publication year filter (default: 2026)")
    parser.add_argument("--max-figures", type=int, default=4, help="Maximum figures to collect (default: 4)")
    parser.add_argument("--min-long-side-px", type=int, default=900, help="Minimum accepted image long side in px")
    parser.add_argument("--offline-fixture", default=None, help="Deterministic offline fixture JSON; disables network")
    parser.add_argument("--skip-download", action="store_true", help="Only write metadata outputs, no figure PNG downloads")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out_dir = Path(args.out)
    forbidden = forbidden_output_reason(out_dir)
    if forbidden:
        print(f"jit_benchmark_hunt: error: {forbidden}", file=sys.stderr)
        return 2
    if args.max_figures <= 0:
        print("jit_benchmark_hunt: error: --max-figures must be positive", file=sys.stderr)
        return 2
    if args.min_long_side_px <= 0:
        print("jit_benchmark_hunt: error: --min-long-side-px must be positive", file=sys.stderr)
        return 2

    errors: list[str] = []
    mode = "offline-fixture" if args.offline_fixture else "live"
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.offline_fixture:
        try:
            records = load_fixture_records(Path(args.offline_fixture), args.perspective)[: args.max_figures]
        except Exception as exc:
            records = []
            errors.append(f"Offline fixture load failed: {exc}")
    else:
        records, errors = fetch_pmc_records(args.query, args.perspective, args.year, args.max_figures)

    if not args.skip_download:
        if args.offline_fixture:
            for idx, rec in enumerate(records):
                filename = re.sub(r"[^A-Za-z0-9_.-]+", "_", rec.get("stem") or f"figure_{idx + 1}").strip("_")
                target = out_dir / f"{filename or f'figure_{idx + 1}'}.png"
                try:
                    width, height = generate_synthetic_png(target, idx)
                    rec["local_png_path"] = str(target)
                    rec["width_px"] = width
                    rec["height_px"] = height
                except Exception as exc:
                    errors.append(f"Synthetic PNG generation failed for {rec.get('figure_label')}: {exc}")
        else:
            for rec in records:
                try:
                    _, download_errors = download_springer_figure(rec, out_dir, args.min_long_side_px)
                    errors.extend(download_errors)
                except Exception as exc:
                    errors.append(
                        f"Download failed for {rec.get('pmcid', 'unknown')} {rec.get('figure_label', '')}: {exc}"
                    )

    write_moodboard(out_dir / "jit_moodboard.md", records, args, mode)
    write_manifest(out_dir / "jit_manifest.json", records, args, mode, errors)
    print(
        json.dumps(
            {
                "mode": mode,
                "figure_count": len(records),
                "downloaded_count": sum(1 for rec in records if rec.get("local_png_path")),
                "moodboard": str(out_dir / "jit_moodboard.md"),
                "manifest": str(out_dir / "jit_manifest.json"),
                "error_count": len(errors),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
