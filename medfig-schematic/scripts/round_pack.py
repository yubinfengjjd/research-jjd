"""Package one prompt round of a schematic, record autonomous loop outputs, and build Pre-Illustrator handoffs.

Layout of the work directory (outside the project):
  schematic.yaml              the spec
  roundN.md                   evaluation of round N-1 + the prompt (one ```text block) + Chinese explanation
  roundN-1_output.png         archived output from round N-1 (via --prev-output)
  roundN_output.png           archived output from round N (via --record-output or --generator-cmd)
  roundN_image_check.json     image_check report for round N
  roundN_upload/prompt.txt    the prompt, ready for built-in image generation or external upload
  roundN_upload/<images>      reference/draft images for this round
  loop_state.json             autonomous loop receipt (rounds, checks, cap)
  illustrator_handoff.json    Pre-Illustrator Sign-off Gate manifest (PENDING_OWNER_APPROVAL)
  signoff_summary.md          single-gate summary for owner sign-off before medfig-illustrator

Usage:
  Manual external mode (explicit legacy web copy-paste flow; allows custom >3 rounds):
    python round_pack.py --dir <work> --round N --manual-external [--prev-output <png>]
                         [--upload <file> [--as <name>]] ... [--spec schematic.yaml] [--mode auto|full|edit]

  Autonomous closed-loop mode (built-in agent image tool or local/authorized hook, max 3 rounds):
    python round_pack.py --dir <work> --round N --autonomous [--max-rounds 3]
                         [--generator-cmd "<cmd with {prompt_file} {output_image} {upload_dir} {round}>"]
    python round_pack.py --dir <work> --round N --record-output <generated.png>

  Pre-Illustrator single sign-off gate:
    python round_pack.py --dir <work> --round N --prepare-handoff [--spec schematic.yaml]

Never deletes anything; an existing archived file with different content is replaced only with --force.
"""
import argparse
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import image_check  # noqa: E402
import prompt_check  # noqa: E402
import schematic_spec  # noqa: E402

BLOCK = re.compile(r"```text\n(.*?)```", re.S)
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
DEFAULT_MAX_ROUNDS = 3
HARD_MAX_AUTONOMOUS_ROUNDS = 3


def extract_prompt(md_text):
    blocks = BLOCK.findall(md_text)
    if len(blocks) != 1:
        raise SystemExit(f"round file must contain exactly one ```text block, found {len(blocks)}")
    return blocks[0].strip() + "\n"


def detect_mode(prompt):
    return "edit" if prompt_check.KEEP.search(prompt) else "full"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_copy(src: Path, dst: Path, force: bool = False) -> None:
    if not src.is_file():
        raise SystemExit(f"file {src} not found")
    if dst.resolve() == src.resolve():
        return
    if dst.exists() and not force and dst.read_bytes() != src.read_bytes():
        raise SystemExit(f"{dst} exists with different content (use --force to replace)")
    shutil.copy2(src, dst)


def _find_round_output(work: Path, n: int) -> Path | None:
    for ext in IMAGE_EXTS:
        cand = work / f"round{n}_output{ext}"
        if cand.is_file():
            return cand
    return None


def _update_loop_state(work: Path, n: int, entry: dict, max_rounds: int = DEFAULT_MAX_ROUNDS) -> Path:
    state_path = work / "loop_state.json"
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))
    else:
        state = {"schema_version": "1.0", "max_rounds": max_rounds, "rounds": {}}
    state["max_rounds"] = max_rounds
    state["updated_at"] = _utc_now()
    rounds = state.setdefault("rounds", {})
    key = str(n)
    merged = dict(rounds.get(key) or {})
    merged.update(entry)
    rounds[key] = merged
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return state_path


def _extract_structural_facts(work: Path) -> str:
    r1 = work / "round1.md"
    if not r1.is_file():
        return ""
    text = r1.read_text(encoding="utf-8")
    m = re.search(r"^##+\s*.*结构事实.*?\n(.*?)(?=^##+\s|^```|\Z)", text, re.M | re.S)
    if not m:
        return ""
    if not m.group(1).strip():
        return ""
    return m.group(0).strip()


class GateBlockedError(ValueError):
    """Raised when a mandatory closed-loop or handoff gate blocks progress (CLI exit 2)."""


def _check_round_cap(n: int, autonomous: bool, max_rounds: int, manual_external: bool = False) -> None:
    if n < 1:
        raise GateBlockedError(f"round must be >= 1, got {n}")
    if max_rounds < 1:
        raise GateBlockedError(f"max_rounds must be >= 1, got {max_rounds}")
    if manual_external:
        return
    if max_rounds > HARD_MAX_AUTONOMOUS_ROUNDS:
        raise GateBlockedError(
            f"max_rounds={max_rounds} exceeds hard autonomous cap of {HARD_MAX_AUTONOMOUS_ROUNDS}: "
            "stop internal iteration at 3 rounds (or pass --manual-external for legacy manual web rounds)"
        )
    if autonomous and n > max_rounds:
        raise GateBlockedError(
            f"autonomous round {n} exceeds max_rounds={max_rounds}: "
            "stop internal iteration and present the best evaluated draft to the owner"
        )
    if n > max_rounds:
        raise GateBlockedError(
            f"round {n} exceeds max_rounds={max_rounds} (hard autonomous cap of {HARD_MAX_AUTONOMOUS_ROUNDS}): "
            "stop internal iteration or pass --manual-external for legacy manual web rounds"
        )
    if n > HARD_MAX_AUTONOMOUS_ROUNDS:
        raise GateBlockedError(
            f"round {n} exceeds hard autonomous cap of {HARD_MAX_AUTONOMOUS_ROUNDS}: "
            "stop internal iteration or pass --manual-external for legacy manual web rounds"
        )


def pack(work, n, prev_output=None, uploads=(), spec_path=None, mode="auto", force=False,
         autonomous=False, max_rounds=DEFAULT_MAX_ROUNDS, generator_cmd=None,
         manual_external=False):
    """Return (ready, lines). ``uploads`` = [(src, name_or_None)]."""
    work = Path(work)
    _check_round_cap(n, autonomous, max_rounds, manual_external=manual_external)
    md = work / f"round{n}.md"
    if not md.is_file():
        raise SystemExit(f"{md} not found: write the round file first")
    lines = []
    if prev_output:
        src = Path(prev_output)
        if not src.is_file():
            raise SystemExit(f"previous output {src} not found")
        dst = work / f"round{n - 1}_output{src.suffix.lower()}"
        _safe_copy(src, dst, force=force)
        lines.append(f"archived previous output -> {dst.name}")
    up = work / f"round{n}_upload"
    up.mkdir(exist_ok=True)
    prompt = extract_prompt(md.read_text(encoding="utf-8"))
    prompt_file = up / "prompt.txt"
    prompt_file.write_text(prompt, encoding="utf-8")
    for src, name in uploads:
        src = Path(src)
        if not src.is_file():
            raise SystemExit(f"upload {src} not found")
        dst = up / (name or src.name)
        _safe_copy(src, dst, force=force)
    m = detect_mode(prompt) if mode == "auto" else mode
    ready = True
    n_err = 0
    n_warn = 0
    spec_path = Path(spec_path) if spec_path else work / "schematic.yaml"
    if spec_path.is_file():
        spec = schematic_spec.load(spec_path)
        issues = schematic_spec.self_check(spec) + prompt_check.check(prompt, spec, m)
        for level, msg in issues:
            lines.append(f"{level}: {msg}")
        n_err = sum(1 for lv, _ in issues if lv == "ERROR")
        n_warn = len(issues) - n_err
        lines.append(f"prompt_check ({m}): {n_err} error(s), {n_warn} warning(s)")
        ready = n_err == 0
    else:
        lines.append(f"WARN: no spec at {spec_path}; prompt not checked")
    files = sorted(p.name for p in up.iterdir() if p.is_file())
    images = [f for f in files if f != "prompt.txt"]
    lines.append(f"{up.name}/: upload {images or 'nothing'} first, then paste prompt.txt "
                 f"({len(prompt)} chars, {m} mode{': same chat' if m == 'edit' else ': new chat'})")

    if autonomous:
        _update_loop_state(work, n, {
            "mode": m,
            "workflow": "autonomous",
            "prompt_file": str(prompt_file),
            "prompt_errors": n_err,
            "prompt_warnings": n_warn,
            "prompt_ready": ready,
            "packed_at": _utc_now(),
        }, max_rounds=max_rounds)
        if ready and generator_cmd:
            # Stage into a fresh per-invocation directory so an existing roundN_output.png
            # can never be silently reused when a generator hook exits 0 without writing.
            with tempfile.TemporaryDirectory(dir=str(work), prefix=f".round{n}_gen_") as gen_tmp:
                staged_out = Path(gen_tmp) / f"round{n}_output.png"
                formatted = generator_cmd.format(
                    prompt_file=str(prompt_file),
                    output_image=str(staged_out),
                    upload_dir=str(up),
                    round=n,
                )
                raw_tokens = shlex.split(formatted, posix=(sys.platform != "win32"))
                cmd = [
                    tok[1:-1] if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'") else tok
                    for tok in raw_tokens
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
                if proc.returncode != 0 or not staged_out.is_file() or staged_out.stat().st_size == 0:
                    detail = (proc.stderr or proc.stdout or "generator exited without writing a new output image").strip()
                    raise GateBlockedError(
                        f"generator hook did not produce a fresh output image for round {n} "
                        f"(exit {proc.returncode}): {detail}"
                    )
                ok_img, rec_lines = record_output(
                    work, n, staged_out, spec_path=spec_path, force=True,
                    max_rounds=max_rounds, autonomous=autonomous,
                    manual_external=manual_external,
                )
                lines.extend(rec_lines)
                ready = ok_img
        elif ready:
            lines.append(
                f"AUTONOMOUS_READY|round={n}/{max_rounds}|mode={m}|prompt={prompt_file}|"
                f"expected_output={work / f'round{n}_output.png'}"
            )

    lines.append("ready" if ready else "NOT ready: fix the errors in the round file and pack again")
    return ready, lines


def record_output(work, n, image_path, spec_path=None, force=False,
                  max_rounds=DEFAULT_MAX_ROUNDS, autonomous=False,
                  manual_external=False):
    """Archive round N generated image and run image_check.py against schematic.yaml."""
    work = Path(work)
    _check_round_cap(n, autonomous, max_rounds, manual_external=manual_external)
    src = Path(image_path)
    if not src.is_file():
        raise SystemExit(f"generated output {src} not found")
    ext = src.suffix.lower() or ".png"
    dst = work / f"round{n}_output{ext}"
    _safe_copy(src, dst, force=force)
    lines = [f"archived round {n} output -> {dst.name}"]

    spec_file = Path(spec_path) if spec_path else work / "schematic.yaml"
    n_err = 0
    n_warn = 0
    report_path = work / f"round{n}_image_check.json"
    rep = {}
    issues = []
    if spec_file.is_file():
        spec = schematic_spec.load(spec_file)
        size, px = image_check.load_pixels(dst)
        issues, rep = image_check.analyse(size, px, spec)
        for level, msg in issues:
            lines.append(f"{level}: {msg}")
        n_err = sum(1 for lv, _ in issues if lv == "ERROR")
        n_warn = len(issues) - n_err
        rep_out = dict(rep)
        rep_out["issues"] = [list(i) for i in issues]
        report_path.write_text(json.dumps(rep_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        lines.append(f"image_check: {n_err} error(s), {n_warn} warning(s)")
    else:
        lines.append(f"WARN: no spec at {spec_file}; image not checked")

    _update_loop_state(work, n, {
        "output_image": str(dst),
        "output_sha256": _sha256_file(dst),
        "image_check_report": str(report_path) if spec_file.is_file() else None,
        "image_errors": n_err,
        "image_warnings": n_warn,
        "recorded_at": _utc_now(),
    }, max_rounds=max_rounds)
    lines.append(
        f"ROUND_OUTPUT|round={n}|image={dst}|image_check_errors={n_err}|image_check_warnings={n_warn}"
    )
    return n_err == 0, lines


def prepare_handoff(work, n, spec_path=None):
    """Build Pre-Illustrator Sign-off Gate artifacts (illustrator_handoff.json + signoff_summary.md)."""
    work = Path(work)
    md = work / f"round{n}.md"
    if not md.is_file():
        raise SystemExit(f"{md} not found: write the round file first")
    out_img = _find_round_output(work, n)
    if out_img is None:
        raise SystemExit(f"round{n}_output.<ext> not found in {work}: record the generated image first")
    spec_file = Path(spec_path) if spec_path else work / "schematic.yaml"
    if not spec_file.is_file():
        raise SystemExit(f"schematic spec not found at {spec_file}")

    spec = schematic_spec.load(spec_file)
    prompt = extract_prompt(md.read_text(encoding="utf-8"))
    mode = detect_mode(prompt)
    prompt_issues = schematic_spec.self_check(spec) + prompt_check.check(prompt, spec, mode)
    prompt_errors = [msg for lv, msg in prompt_issues if lv == "ERROR"]

    size, px = image_check.load_pixels(out_img)
    img_issues, img_rep = image_check.analyse(size, px, spec)
    img_errors = [msg for lv, msg in img_issues if lv == "ERROR"]
    img_warnings = [msg for lv, msg in img_issues if lv == "WARN"]
    facts_md = _extract_structural_facts(work)

    lines = []
    for err in prompt_errors:
        lines.append(f"ERROR (prompt): {err}")
    for err in img_errors:
        lines.append(f"ERROR (image): {err}")
    if not facts_md:
        lines.append("ERROR (facts): missing non-empty '## 结构事实' section in round1.md (verify code/config before handoff)")
    if prompt_errors or img_errors or not facts_md:
        lines.append(
            f"HANDOFF_BLOCKED|prompt_errors={len(prompt_errors)}|image_errors={len(img_errors)}"
            f"|facts_errors={0 if facts_md else 1}"
        )
        return False, lines

    img_sha = _sha256_file(out_img)
    handoff = {
        "schema_version": "1.0",
        "created_at": _utc_now(),
        "figure": spec.get("figure"),
        "round": n,
        "signoff_status": "PENDING_OWNER_APPROVAL",
        "untouched_reference": str(out_img.resolve()),
        "untouched_reference_sha256": img_sha,
        "spec_path": str(spec_file.resolve()),
        "round_file": str(md.resolve()),
        "canvas_spec": {
            "width_mm": spec.get("width_mm"),
            "aspect": spec.get("aspect"),
            "size_px": img_rep.get("size_px"),
        },
        "canonical_palette": spec.get("palette"),
        "distinct_groups": spec.get("distinct_groups"),
        "image_slots": spec.get("image_slots"),
        "labels": spec.get("labels_flat"),
        "image_check_summary": {
            "errors": 0,
            "warnings": len(img_warnings),
            "warning_messages": img_warnings,
            "distinct_measured": img_rep.get("distinct_measured", {}),
            "off_palette_share": img_rep.get("off_palette_share"),
        },
        "structural_facts_present": bool(facts_md),
        "illustrator_next_steps": [
            "Await single owner sign-off on signoff_summary.md and untouched_reference.",
            "Run medfig-illustrator/scripts/measure_reference_scaffold.py measure --image <untouched_reference> --spec <spec_path> --out reference-measurements.json.",
            "Reconstruct true-vector Master SVG snapping any drifted colours back to canonical_palette and keeping image_slots as empty boxes (or explicit -AllowRaster user assets).",
        ],
    }
    handoff_path = work / "illustrator_handoff.json"
    handoff_path.write_text(json.dumps(handoff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary_lines = [
        f"# Pre-Illustrator Sign-Off Gate — {spec.get('figure') or 'Schematic'} (Round {n})",
        "",
        "- **Status**: `PENDING_OWNER_APPROVAL` (single sign-off before local Illustrator vector reconstruction)",
        f"- **Untouched Reference**: `{out_img.resolve()}`",
        f"- **SHA-256**: `{img_sha}`",
        f"- **Spec**: `{spec_file.resolve()}`",
        f"- **Automated Gates**: `prompt_check` = 0 ERROR; `image_check` = 0 ERROR, {len(img_warnings)} WARN",
        f"- **Empty Image Slots (must stay empty or use explicit `-AllowRaster` later)**: {', '.join(spec.get('image_slots') or ['(none)']) }",
        "",
    ]
    if img_warnings:
        summary_lines.append("## Image Check Warnings (for Illustrator R8 colour recovery / review)")
        for w in img_warnings:
            summary_lines.append(f"- {w}")
        summary_lines.append("")
    if facts_md:
        summary_lines.append("## Structural Facts (from code/config)")
        summary_lines.append(facts_md)
        summary_lines.append("")
    summary_lines.extend([
        "## Owner Decision",
        "- Reply **Approve** to hand this untouched reference + canonical palette directly to `medfig-illustrator`.",
        "- Or list specific edits to trigger a targeted follow-up round.",
    ])
    summary_path = work / "signoff_summary.md"
    summary_path.write_text("\n".join(summary_lines) + "\n", encoding="utf-8")

    _update_loop_state(work, n, {
        "handoff_manifest": str(handoff_path),
        "signoff_summary": str(summary_path),
        "signoff_status": "PENDING_OWNER_APPROVAL",
    })
    lines.append(f"HANDOFF_READY|manifest={handoff_path}|summary={summary_path}|sha256={img_sha}")
    return True, lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", required=True)
    ap.add_argument("--round", type=int, required=True)
    ap.add_argument("--prev-output")
    ap.add_argument("--upload", action="append", default=[])
    ap.add_argument("--as", dest="as_", action="append", default=[],
                    help="new file name for the --upload at the same position")
    ap.add_argument("--spec")
    ap.add_argument("--mode", choices=("auto", "full", "edit"), default="auto")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--manual-external", action="store_true",
                    help="Explicitly select the legacy external-web copy-paste packaging flow")
    ap.add_argument("--autonomous", action="store_true",
                    help="Run closed-loop autonomous packaging (enforces --max-rounds and records loop_state.json)")
    ap.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS,
                    help="Maximum internal iterations (hard-capped at 3 unless --manual-external is set)")
    ap.add_argument("--generator-cmd",
                    help="Optional local/authorized generator command template with {prompt_file} {output_image} {upload_dir} {round}")
    ap.add_argument("--record-output",
                    help="Archive the image produced in round N and run image_check.py automatically")
    ap.add_argument("--prepare-handoff", action="store_true",
                    help="Validate round N prompt + output and emit Pre-Illustrator Sign-off Gate artifacts")
    a = ap.parse_args(argv)
    if a.manual_external and a.autonomous:
        ap.error("--manual-external and --autonomous are mutually exclusive")
    if a.generator_cmd and not a.autonomous:
        ap.error("--generator-cmd requires --autonomous")
    if len(a.as_) > len(a.upload):
        ap.error("more --as than --upload")

    try:
        _check_round_cap(a.round, a.autonomous, a.max_rounds, manual_external=a.manual_external)
        if a.record_output:
            ok, lines = record_output(
                a.dir, a.round, a.record_output, a.spec, a.force, a.max_rounds,
                autonomous=a.autonomous, manual_external=a.manual_external,
            )
            print("\n".join(lines))
            return 0 if ok else 1

        if a.prepare_handoff:
            ok, lines = prepare_handoff(a.dir, a.round, a.spec)
            print("\n".join(lines))
            return 0 if ok else 2

        names = a.as_ + [None] * (len(a.upload) - len(a.as_))
        ready, lines = pack(
            a.dir, a.round, a.prev_output, list(zip(a.upload, names)), a.spec, a.mode, a.force,
            autonomous=a.autonomous, max_rounds=a.max_rounds, generator_cmd=a.generator_cmd,
            manual_external=a.manual_external,
        )
        print("\n".join(lines))
        return 0 if ready else 1
    except GateBlockedError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
