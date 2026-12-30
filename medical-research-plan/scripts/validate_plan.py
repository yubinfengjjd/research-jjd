#!/usr/bin/env python3
"""Lightweight, zero-dependency checker for rolling medical research plans.

Checks that project-plan.md is clean, readable, scientifically grounded,
free of leftover template placeholders or raw JSON/details pollution, and
(optionally) aligned with a medimg-experiment v3 study-config.json.

Exit 0: checks pass (warnings may still be reported).
Exit 1: blocking errors found.
Exit 2: invalid CLI arguments or unreadable input file.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote


CORE_SECTION_PATTERNS = [
    ('problem_and_hypothesis', r'问题|假设|背景|motivation|hypothesis|question'),
    ('data_and_split', r'数据|划分|队列|data|split|cohort'),
    ('baseline_or_literature', r'基线|文献|锚点|baseline|literature|anchor'),
    ('method_and_experiment', r'方法|实验|设计|指标|统计|method|experiment|metric'),
    ('budget_or_handoff', r'预算|算力|交接|实施|budget|handoff|compute|engineering'),
    ('risks_or_limitations', r'风险|限制|待办|审稿|risk|limitation|todo|reviewer'),
]

LEAKAGE_PATTERNS = re.compile(
    r'患者|病例|独立单位|防泄漏|不重叠|patient_id|patient-level|group_unit|split_audit|leakage|disjoint',
    re.I,
)
METRIC_PATTERNS = re.compile(
    r'主指标|主要指标|主要终点|primary[_ ]metric|bacc|auroc|auprc|dice|hd95|macro[_-]?f1|c-index|mae|rmse',
    re.I,
)
BASELINE_PATTERNS = re.compile(
    r'基线|对照|baseline|nnU-Net|comparator|参照',
    re.I,
)
TEMPLATE_PLACEHOLDERS = [
    '{研究标题}',
    '交付前删除本提示行与未填占位',
    '[TODO:',
    '填写当前核心研究假设',
]
POLLUTION_PATTERNS = [
    ('<details>', '正文中混入了 <details> 折叠历史残骸，应归档至 _archive/ 而非堆在活跃计划书中'),
    ('<!-- medexp:current-status:begin -->', '正文中残留旧版机器状态投影块，请清理为纯人类可读 Markdown'),
    ('"scientific_contract":', '正文中混入了裸 JSON 契约块，请改用简洁可读文本/表格'),
]

TRACK_TOKEN_RE = re.compile(r'(?<![A-Za-z0-9_])Track\s*(MC|M|C)(?![A-Za-z0-9_])')
MEDAI_ANCHOR_RES = [
    re.compile(r'MedAI\s*(?:双轨)?定位(?:轨)?', re.I),
    re.compile(r'双轨定位'),
    re.compile(r'plan_schema\s*:\s*medai-v2', re.I),
    re.compile(r'高一档期刊[^\n]{0,100}对标卡'),
    re.compile(r'4\s*列对标卡'),
    re.compile(r'四轴单归属|单归属自查'),
    re.compile(r'(?<![A-Za-z0-9_])Track\s*(?:MC|M|C)\s*[（(]\s*(?:方法创新|临床验证|双轮均衡)'),
]
NEGATION_RE = re.compile(r'(?:非|并非|不是|而非|区别于|不同于|rather\s+than|instead\s+of|not)\s*$', re.I)

BENCHMARK_HEADER_PATTERNS = [
    re.compile(r'论文|文献|作者|年份|paper|study|year', re.I),
    re.compile(r'方法|模型|数据|规模|样本|method|model|data|cohort|size', re.I),
    re.compile(r'指标|基线|性能|结果|metric|baseline|performance|auroc|dice|bacc', re.I),
    re.compile(r'增量|局限|差距|差异|不足|delta|increment|limitation|gap', re.I),
]

FOUR_AXIS_ANCHOR_RE = re.compile(r'四轴单归属|单归属自查|四轴归属')
AXIS_PATTERNS = [
    ('clinical_validation', re.compile(r'临床验证(?:轴)?|临床(?:轴)?|(?<![a-z0-9_])clinical(?:_validation)?(?:_axis)?(?![a-z0-9_])', re.I)),
    ('problem', re.compile(r'问题(?:轴)?|(?<![a-z0-9_])problem(?:_axis)?(?![a-z0-9_])', re.I)),
    ('data', re.compile(r'数据(?:轴)?|(?<![a-z0-9_])data(?:_axis)?(?![a-z0-9_])', re.I)),
    ('method', re.compile(r'方法(?:轴)?|(?<![a-z0-9_])method(?:_axis)?(?![a-z0-9_])', re.I)),
]
EXPLICIT_MULTI_AXIS_RE = re.compile(r'双轴|多轴|兼属|同时归属|跨轴', re.I)
CHANGE_FIELD_RE = r'(?:改动项|改动内容|改动|change(?:\s+item)?|item)'
AXIS_FIELD_RE = r'(?:所属单一创新轴|所属单一轴|所属轴|归属单一创新轴|归属单一轴|归属轴|创新轴|single[_\s-]*axis|innovation[_\s-]*axis|axis)'


def _extract_h2(text: str) -> list[str]:
    return [m.group(1).strip() for m in re.finditer(r'^##\s+(.+)$', text, re.M)]


def _line_has_explicit_track_declaration(line: str) -> bool:
    if not _track_mentions(line):
        return False
    if re.search(r'定位轨|双轨定位|MedAI\s*定位|研究轨', line, re.I):
        return True
    if re.search(r'(?:定位为|定位于)\s*`?\s*Track\s*(?:MC|M|C)\b', line):
        return True
    if re.search(r'(?<![A-Za-z0-9_])Track\s*(?:MC|M|C)\s*[（(]\s*(?:方法创新|临床验证|双轮均衡)', line):
        return True
    return False


def _has_medai_anchor(text: str) -> bool:
    if any(pat.search(text) for pat in MEDAI_ANCHOR_RES):
        return True
    return any(_line_has_explicit_track_declaration(line) for line in text.splitlines())


def _track_mentions(text: str) -> list[tuple[str, int, int]]:
    return [(f'Track {m.group(1)}', m.start(), m.end()) for m in TRACK_TOKEN_RE.finditer(text)]


def _blank_parenthesized(text: str) -> str:
    pat = re.compile(r'\([^()]*\)|（[^（）]*）')
    out = text
    while True:
        new = pat.sub(lambda m: ' ' * (m.end() - m.start()), out)
        if new == out:
            return out
        out = new


def _is_negated_mention(line: str, start: int) -> bool:
    prefix = line[max(0, start - 24):start]
    return bool(NEGATION_RE.search(prefix))


def _active_track_mentions(line: str, *, outside_only: bool = True) -> list[str]:
    masked = _blank_parenthesized(line)
    out = []
    for canonical, start, end in _track_mentions(line):
        if outside_only and not masked[start:end].strip():
            continue
        if _is_negated_mention(line, start):
            continue
        out.append(canonical)
    return out


def _validate_medai_track(text: str) -> tuple[str | None, list[str]]:
    errors: list[str] = []
    lines = text.splitlines()

    uncleaned_lines = []
    for no, line in enumerate(lines, 1):
        distinct = {m[0] for m in _track_mentions(_blank_parenthesized(line))}
        if len(distinct) == 3:
            uncleaned_lines.append(no)
    if uncleaned_lines:
        errors.append(
            'MedAI 定位轨存在未清理的三选一模板占位（同一行同时保留 Track M / Track C / Track MC），'
            f'请只保留一个最终定位轨（行: {", ".join(map(str, uncleaned_lines))}）'
        )

    positioning_indices = [
        idx for idx, line in enumerate(lines)
        if re.search(r'定位轨|双轨定位', line)
    ]
    declaration_indices: list[int] = []
    for idx in positioning_indices:
        if _track_mentions(lines[idx]):
            declaration_indices.append(idx)
            continue
        for j in range(idx + 1, min(len(lines), idx + 4)):
            probe = lines[j]
            if re.match(r'^\s{0,3}#{1,6}\s+', probe):
                break
            if _track_mentions(probe):
                declaration_indices.append(j)
                break
            if probe.strip():
                break
    if not declaration_indices and positioning_indices:
        declaration_indices = positioning_indices[:1]
    declaration_indices = sorted(set(declaration_indices))

    candidates: list[str] = []
    conflict_lines: list[int] = []
    if declaration_indices:
        for idx in declaration_indices:
            line = lines[idx]
            active = _active_track_mentions(line, outside_only=True)
            distinct = sorted(set(active))
            if len(distinct) > 1:
                conflict_lines.append(idx + 1)
            elif len(distinct) == 1:
                candidates.append(distinct[0])
            else:
                active_anywhere = _active_track_mentions(line, outside_only=False)
                distinct_anywhere = sorted(set(active_anywhere))
                if len(distinct_anywhere) == 1:
                    candidates.append(distinct_anywhere[0])
    else:
        fallback_candidates: list[str] = []
        for idx, line in enumerate(lines, 1):
            if not _track_mentions(line):
                continue
            is_declarationish = _line_has_explicit_track_declaration(line)
            if not is_declarationish:
                continue
            active = _active_track_mentions(line, outside_only=True)
            distinct = sorted(set(active))
            if len(distinct) > 1:
                conflict_lines.append(idx)
            elif len(distinct) == 1:
                fallback_candidates.append(distinct[0])
        candidates.extend(fallback_candidates)

    if conflict_lines:
        errors.append(
            'MedAI 定位轨声明行存在多个相互冲突的轨线选择，'
            f'必须三选一并删除其他选项（行: {", ".join(map(str, sorted(set(conflict_lines))))}）'
        )

    distinct_candidates = sorted(set(candidates))
    if len(distinct_candidates) > 1:
        errors.append(f'MedAI 定位轨在计划书中声明不一致（{", ".join(distinct_candidates)}），必须只保留一个')
    elif len(distinct_candidates) == 1:
        track = distinct_candidates[0]
        if not uncleaned_lines and not conflict_lines:
            return track, errors
        return track, errors

    if not uncleaned_lines and not conflict_lines:
        errors.append('缺少明确的 MedAI 双轨定位声明：必须单独选择 Track M、Track C 或 Track MC 之一')
    return None, errors


def _split_md_table_row(line: str) -> list[str] | None:
    if '|' not in line:
        return None
    s = line.strip()
    parts: list[str] = []
    buf: list[str] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == '\\' and i + 1 < len(s) and s[i + 1] == '|':
            buf.append('|')
            i += 2
            continue
        if ch == '|':
            parts.append(''.join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append(''.join(buf).strip())
    if s.startswith('|') and parts and parts[0] == '':
        parts = parts[1:]
    if s.endswith('|') and parts and parts[-1] == '':
        parts = parts[:-1]
    return parts


def _is_separator_cells(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r'\s*:?-{2,}:?\s*', c or '') for c in cells)


def _is_table_body_line(lines: list[str], idx: int) -> bool:
    stripped = lines[idx].strip()
    if not stripped or '|' not in stripped:
        return False
    if re.match(r'^#{1,6}\s+', stripped):
        return False
    if re.match(r'^(?:```|~~~)', stripped):
        return False
    if re.match(r'^(?:[-*+]\s+|\d+[.)、]\s+|>\s*)', stripped):
        return False
    if idx + 1 < len(lines):
        next_cells = _split_md_table_row(lines[idx + 1])
        cur_cells = _split_md_table_row(lines[idx])
        if cur_cells and next_cells and len(cur_cells) == len(next_cells) and _is_separator_cells(next_cells):
            return False
    return True


def _parse_markdown_tables(text: str) -> list[dict]:
    lines = text.splitlines()
    tables: list[dict] = []
    i = 0
    while i + 1 < len(lines):
        header = _split_md_table_row(lines[i])
        sep = _split_md_table_row(lines[i + 1])
        if header and sep and len(header) == len(sep) and _is_separator_cells(sep):
            rows: list[list[str]] = []
            row_lines: list[int] = []
            j = i + 2
            while j < len(lines):
                if not _is_table_body_line(lines, j):
                    break
                row = _split_md_table_row(lines[j])
                if row is None:
                    break
                rows.append(row)
                row_lines.append(j + 1)
                j += 1
            tables.append({'header': header, 'rows': rows, 'row_lines': row_lines, 'line': i + 1})
            i = max(j, i + 1)
        else:
            i += 1
    return tables


def _is_placeholder_cell(cell: str) -> bool:
    cleaned = re.sub(r'[`*_~]', '', cell).strip()
    if not cleaned:
        return True
    low = cleaned.lower()
    if any(tok in cleaned for tok in ('{待填', '待填', '待补', '待定', '待核', '待补充', '待完善')):
        return True
    if re.search(r'(?<![a-z0-9])(?:todo|tbd|tbc|placeholder)(?![a-z0-9])', low):
        return True
    if low in {'n/a', 'na', 'none', 'null', 'nil', '待'}:
        return True
    if not re.sub(r'[\s.。…—–\-_,，;；:：/\\|()（）\[\]【】]+', '', cleaned):
        return True
    return False


_DOI_EXTRACT_RE = re.compile(
    r'(?:https?://(?:dx\.)?doi\.org/|doi\s*[:：]\s*)?(10\.\d{4,9}(?:/|%2f)[^\s)\]>,"\'；;。），、】』」”’]+)',
    re.I,
)
_ARXIV_DOI_RE = re.compile(
    r'^10\.48550/arxiv\.((?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z-]+)?/\d{7}))(?:v\d+)?$',
    re.I,
)
_PMID_EXTRACT_RE = re.compile(
    r'(?:pmid\s*[:：#]?\s*|https?://(?:www\.)?(?:ncbi\.nlm\.nih\.gov/pubmed|pubmed\.ncbi\.nlm\.nih\.gov)/)(\d{4,10})(?!\d)',
    re.I,
)
_PMCID_EXTRACT_RE = re.compile(
    r'(?:https?://(?:(?:www\.)?ncbi\.nlm\.nih\.gov/pmc|pmc\.ncbi\.nlm\.nih\.gov)/articles/|(?<![a-z0-9]))(pmc\d{5,10})(?!\d)',
    re.I,
)
_ARXIV_EXTRACT_RE = re.compile(
    r'(?:arxiv\s*[:：./]\s*|https?://(?:www\.)?arxiv\.org/(?:abs|pdf|html)/)'
    r'((?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z-]+)?(?:/|%2f)\d{7}))(?:v\d+)?(?:\.pdf)?(?![0-9])',
    re.I,
)
_ID_TRAILING_PUNCT = '.,;:)]}>。）；，"\''


def _norm_entity_key(text: str) -> str:
    cleaned = re.sub(r'[`*_~]', '', text).strip().lower()
    return re.sub(r'[\s,.;:，。；：()（）\[\]【】\-—–/_|]+', '', cleaned)


def _extract_canonical_paper_ids(primary_citation_cell: str) -> list[str]:
    """Extract normalized persistent bibliographic identifiers from column 0 (primary citation) only.

    Unifies equivalent persistent identifier namespaces:
      - DataCite official arXiv DOIs (10.48550/arXiv.<id>[vN]) and arXiv IDs/URLs -> arxiv:<base_id>
      - DOI URLs / prefixed / bare / percent-encoded DOIs -> doi:<lowercase_doi>
      - PubMed URLs / PMIDs -> pmid:<digits>
      - PMC URLs / PMCIDs -> pmcid:<pmc_lower>
    """
    # Strip Markdown emphasis/code markers while preserving underscores inside DOIs.
    raw = re.sub(r'[`*~]', '', primary_citation_cell or '')
    ids: list[str] = []
    seen: set[str] = set()

    def _add(cid: str) -> None:
        if cid not in seen:
            seen.add(cid)
            ids.append(cid)

    for m in _DOI_EXTRACT_RE.finditer(raw):
        doi = unquote(m.group(1)).strip().rstrip(_ID_TRAILING_PUNCT).rstrip('/').lower()
        # Strip trailing query/fragment if attached via doi.org URL.
        doi = re.split(r'[?#]', doi, maxsplit=1)[0].rstrip(_ID_TRAILING_PUNCT).rstrip('/')
        if re.fullmatch(r'10\.\d{4,9}/\S+', doi):
            arxiv_doi_m = _ARXIV_DOI_RE.fullmatch(doi)
            if arxiv_doi_m is not None:
                _add(f'arxiv:{arxiv_doi_m.group(1).lower()}')
            else:
                _add(f'doi:{doi}')

    for m in _PMID_EXTRACT_RE.finditer(raw):
        digits = m.group(1).lstrip('0') or m.group(1)
        _add(f'pmid:{digits}')

    for m in _PMCID_EXTRACT_RE.finditer(raw):
        _add(f'pmcid:{m.group(1).lower()}')

    for m in _ARXIV_EXTRACT_RE.finditer(raw):
        arxiv_id = unquote(m.group(1)).strip().lower()
        _add(f'arxiv:{arxiv_id}')

    return ids


def _validate_benchmark_card(text: str) -> list[str]:
    best_eval: dict | None = None
    for table in _parse_markdown_tables(text):
        header = table['header']
        if len(header) != 4:
            continue
        if not all(pat.search(cell or '') for pat, cell in zip(BENCHMARK_HEADER_PATTERNS, header)):
            continue
        seen_text_keys: dict[str, tuple[int, list[str]]] = {}
        seen_ids: dict[str, int] = {}
        unique_complete = 0
        duplicate_rows: list[tuple[str, int]] = []
        duplicate_id_rows: list[tuple[str, int, str, int]] = []
        incomplete_rows: list[int] = []
        malformed_col_rows: list[tuple[int, int]] = []
        placeholder_only_rows = 0
        for row, line_no in zip(table['rows'], table['row_lines']):
            if len(row) != 4:
                malformed_col_rows.append((line_no, len(row)))
                continue
            flags = [not _is_placeholder_cell(c) for c in row]
            if not any(flags):
                placeholder_only_rows += 1
                continue
            if not all(flags):
                incomplete_rows.append(line_no)
                continue
            paper_key = _norm_entity_key(row[0])
            if not paper_key:
                incomplete_rows.append(line_no)
                continue
            paper_ids = _extract_canonical_paper_ids(row[0])
            matched_id = next((cid for cid in paper_ids if cid in seen_ids), None)
            if matched_id is not None:
                duplicate_id_rows.append((row[0].strip(), line_no, matched_id, seen_ids[matched_id]))
                for cid in paper_ids:
                    seen_ids.setdefault(cid, seen_ids[matched_id])
                continue
            if paper_key in seen_text_keys:
                prev_ln, prev_ids = seen_text_keys[paper_key]
                # Only treat identical col-0 text as distinct if both rows carry disjoint explicit IDs of the same scheme.
                prev_schemes = {cid.split(':', 1)[0] for cid in prev_ids}
                cur_schemes = {cid.split(':', 1)[0] for cid in paper_ids}
                if not (paper_ids and prev_ids and (prev_schemes & cur_schemes)):
                    duplicate_rows.append((row[0].strip(), line_no))
                    continue
            unique_complete += 1
            seen_text_keys.setdefault(paper_key, (line_no, paper_ids))
            for cid in paper_ids:
                seen_ids[cid] = line_no
        cand = {
            'unique_complete': unique_complete,
            'incomplete_rows': incomplete_rows,
            'malformed_col_rows': malformed_col_rows,
            'duplicate_rows': duplicate_rows,
            'duplicate_id_rows': duplicate_id_rows,
            'placeholder_only_rows': placeholder_only_rows,
        }
        if best_eval is None or cand['unique_complete'] > best_eval['unique_complete']:
            best_eval = cand

    if best_eval is None:
        return ['缺少高一档期刊近期 3–5 篇同任务论文的 4 列对标卡（论文/年份｜方法与数据规模｜主指标基线｜相对增量与局限）']

    errors: list[str] = []
    if best_eval['malformed_col_rows']:
        cols_desc = '；'.join(f'行 {ln}（仅 {cnt} 列）' if cnt < 4 else f'行 {ln}（{cnt} 列）' for ln, cnt in best_eval['malformed_col_rows'][:8])
        errors.append(
            f'高一档期刊同任务论文 4 列对标卡存在缺列或列数不符的数据行（须满 4 列：{cols_desc}）'
        )
    if best_eval['incomplete_rows']:
        errors.append(
            '高一档期刊同任务论文 4 列对标卡存在未填齐或含占位词的数据行（4 列须全部实质填写，行: '
            + ', '.join(map(str, best_eval['incomplete_rows'][:8]))
            + '）'
        )
    if best_eval['placeholder_only_rows']:
        errors.append(
            f'高一档期刊同任务论文 4 列对标卡包含 {best_eval["placeholder_only_rows"]} 行未清理的纯占位符行，请删除或替换为真实代表作'
        )
    if best_eval['duplicate_id_rows']:
        dups_id = '；'.join(
            f'行 {ln} "{name}" 与行 {first_ln} 共享同一文献标识 {cid}'
            for name, ln, cid, first_ln in best_eval['duplicate_id_rows'][:6]
        )
        errors.append(f'高一档期刊同任务论文 4 列对标卡存在对标文献重复（同一 DOI/文献标识重复引用）：{dups_id}')
    if best_eval['duplicate_rows']:
        dups = '；'.join(f'行 {ln} "{name}"' for name, ln in best_eval['duplicate_rows'][:6])
        errors.append(f'高一档期刊同任务论文 4 列对标卡存在重复论文条目（须互不重复）：{dups}')
    n_unique = best_eval['unique_complete']
    if n_unique < 3:
        errors.append(
            '高一档期刊同任务论文 4 列对标卡有效不同论文数不足：'
            f'需要 3–5 篇互不重复且 4 列齐备的代表作，当前仅 {n_unique} 篇（重复行/占位行/缺列行不计入）'
        )
    elif n_unique > 5:
        errors.append(
            '高一档期刊同任务论文 4 列对标卡超出精炼范围：'
            f'应聚焦高一档目标期刊近期 3–5 篇同任务代表作，当前共 {n_unique} 篇'
        )
    return errors


def _axes_in_assignment(expr: str) -> tuple[set[str], bool]:
    found = {
        axis for axis, pat in AXIS_PATTERNS
        if pat.search(expr)
    }
    explicit_multi = bool(EXPLICIT_MULTI_AXIS_RE.search(expr))
    return found, explicit_multi


def _classify_axis_assignment(expr: str) -> tuple[str, set[str]]:
    if _is_placeholder_cell(expr):
        return 'empty', set()
    found, explicit_multi = _axes_in_assignment(expr)
    if explicit_multi or len(found) > 1:
        return 'multi', found
    if len(found) == 1:
        return 'single', found
    return 'unknown', found


def _table_is_change_axis_table(table: dict) -> tuple[bool, int | None, int | None]:
    header = table['header']
    axis_cols = [i for i, cell in enumerate(header) if re.search(r'轴|axis', cell, re.I)]
    change_cols = [i for i, cell in enumerate(header) if re.search(r'改动|change|item', cell, re.I)]
    if not axis_cols or not change_cols:
        return False, None, None
    axis_i = next((i for i in axis_cols if re.search(r'所属|axis', header[i], re.I)), axis_cols[0])
    return True, change_cols[0], axis_i


def _extract_table_axis_mappings(text: str) -> tuple[list[tuple[str, str, int]], bool, list[str]]:
    mappings: list[tuple[str, str, int]] = []
    short_row_msgs: list[str] = []
    explicit_table = False
    for table in _parse_markdown_tables(text):
        is_axis_table, change_i, axis_i = _table_is_change_axis_table(table)
        if not is_axis_table or change_i is None or axis_i is None:
            continue
        explicit_table = True
        expected_cols = len(table['header'])
        for row, line_no in zip(table['rows'], table['row_lines']):
            change = row[change_i].strip() if change_i < len(row) else ''
            axis = row[axis_i].strip() if axis_i < len(row) else ''
            if len(row) < expected_cols:
                short_row_msgs.append(
                    f'行 {line_no}: 仅 {len(row)}/{expected_cols} 列（"{change or "(空)"}" -> "{axis or "(缺列)"}"）'
                )
                if change and axis:
                    mappings.append((change, axis, line_no))
                continue
            if not change and not axis:
                continue
            mappings.append((change, axis, line_no))
    return mappings, explicit_table, short_row_msgs


def _clean_mapping_line(line: str) -> str:
    s = re.sub(r'^\s*(?:[-*+]\s*|\d+[.)、]\s*)', '', line.strip())
    return re.sub(r'[`*]', '', s).strip()


def _extract_bullet_axis_mappings(text: str) -> list[tuple[str, str, int]]:
    mappings: list[tuple[str, str, int]] = []
    change_first = re.compile(
        rf'{CHANGE_FIELD_RE}\s*[:：=]\s*(?P<change>.+?)\s*[;；,，、]\s*{AXIS_FIELD_RE}\s*[:：=]\s*(?P<axis>.*?)\s*$',
        re.I,
    )
    axis_first = re.compile(
        rf'{AXIS_FIELD_RE}\s*[:：=]\s*(?P<axis>.+?)\s*[;；,，、]\s*{CHANGE_FIELD_RE}\s*[:：=]\s*(?P<change>.+?)\s*$',
        re.I,
    )
    in_four_axis_block = False
    for line_no, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if re.match(r'^#{1,6}\s+', stripped):
            in_four_axis_block = bool(FOUR_AXIS_ANCHOR_RE.search(stripped))
            continue
        if FOUR_AXIS_ANCHOR_RE.search(stripped) and not re.search(r'(?:→|->|=>|—|–)', stripped):
            in_four_axis_block = True
            continue
        if '|' in raw:
            continue
        line = _clean_mapping_line(raw)
        if not line:
            continue
        m = change_first.search(line) or axis_first.search(line)
        if m:
            mappings.append((m.group('change').strip(), m.group('axis').strip(), line_no))
            continue
        if in_four_axis_block and re.match(r'^\s*(?:[-*+]|\d+[.)、])\s+', raw):
            parts = re.split(r'\s*(?:→|->|=>|—|–)\s*', line, maxsplit=1)
            if len(parts) == 2 and len(parts[1].strip()) <= 48 and (
                re.search(r'轴|axis|problem|data|method|clinical', parts[1], re.I)
                or _is_placeholder_cell(parts[1])
            ):
                change, axis = parts[0].strip(), parts[1].strip()
                if change or axis:
                    mappings.append((change, axis, line_no))
                    continue
    return mappings


def _validate_four_axis_single_ownership(text: str) -> list[str]:
    errors: list[str] = []
    anchor_present = bool(FOUR_AXIS_ANCHOR_RE.search(text))
    table_mappings, explicit_table, short_row_msgs = _extract_table_axis_mappings(text)
    bullet_mappings = _extract_bullet_axis_mappings(text)
    mappings = table_mappings + bullet_mappings

    if not anchor_present and not explicit_table and not mappings and not short_row_msgs:
        errors.append('缺少四轴单归属自查内容（问题/数据/方法/临床验证四轴，同一改动仅归属一轴）')

    valid_mappings = 0
    placeholder_msgs: list[str] = []
    violation_msgs: list[str] = []
    unknown_msgs: list[str] = []
    axes_by_change: dict[str, list[tuple[str, str, int]]] = {}
    for change, axis_expr, line_no in mappings:
        if _is_placeholder_cell(change) or _is_placeholder_cell(axis_expr):
            placeholder_msgs.append(f'行 {line_no}: "{change or "(空)"}" -> "{axis_expr or "(空)"}"')
            continue
        kind, found = _classify_axis_assignment(axis_expr)
        if kind == 'single':
            valid_mappings += 1
            canon_axis = next(iter(found))
            ckey = _norm_entity_key(change)
            if ckey:
                axes_by_change.setdefault(ckey, []).append((change, canon_axis, line_no))
        elif kind == 'multi':
            violation_msgs.append(f'行 {line_no}: "{change}" 归属为 "{axis_expr}"')
        elif kind == 'unknown':
            unknown_msgs.append(f'行 {line_no}: "{change}" 的轴标注 "{axis_expr}" 不是有效四轴之一')

    cross_row_msgs: list[str] = []
    for _ckey, recs in axes_by_change.items():
        distinct_axes = sorted({ax for _, ax, _ in recs})
        if len(distinct_axes) > 1:
            line_list = ', '.join(str(ln) for _, _, ln in recs)
            cross_row_msgs.append(
                f'"{recs[0][0]}" 跨行归属多个不同轴 ({", ".join(distinct_axes)}; 行 {line_list})'
            )

    if short_row_msgs:
        errors.append(
            '四轴单归属自查表存在缺列数据行（须填齐表头各列：'
            + '；'.join(short_row_msgs[:6])
            + ('；…' if len(short_row_msgs) > 6 else '')
            + '）'
        )
    if placeholder_msgs:
        errors.append(
            '四轴单归属自查存在未填或占位映射行（'
            + '；'.join(placeholder_msgs[:6])
            + ('；…' if len(placeholder_msgs) > 6 else '')
            + '）'
        )
    if violation_msgs:
        errors.append(
            '四轴单归属违规：同一改动仅允许归属单一轴，禁止合并/多轴标注（'
            + '；'.join(violation_msgs[:6])
            + ('；…' if len(violation_msgs) > 6 else '')
            + '）'
        )
    if cross_row_msgs:
        errors.append(
            '四轴单归属跨行冲突：同名改动项不得分多行归属不同轴（'
            + '；'.join(cross_row_msgs[:6])
            + ('；…' if len(cross_row_msgs) > 6 else '')
            + '）'
        )
    if unknown_msgs:
        errors.append('四轴归属标注无效：' + '；'.join(unknown_msgs[:6]) + ('；…' if len(unknown_msgs) > 6 else ''))
    if valid_mappings == 0:
        errors.append('四轴单归属自查缺少至少 1 条具体的“改动项 → 单一轴”映射')
    return errors


def _validate_medai_structure(text: str) -> tuple[str | None, list[str]]:
    track, errors = _validate_medai_track(text)
    errors.extend(_validate_benchmark_card(text))
    errors.extend(_validate_four_axis_single_ownership(text))
    return track, errors


def validate_plan(plan_path: Path, mode: str = 'rolling',
                  study_config_path: Path | None = None, *,
                  strict_medai: bool = False) -> dict:
    errors: list[str] = []
    warnings: list[str] = []

    if not plan_path.is_file():
        raise FileNotFoundError(f'计划书不存在: {plan_path}')
    text = plan_path.read_text(encoding='utf-8-sig')
    if not text.strip():
        errors.append('计划书内容为空')
        return {
            'valid': False,
            'plan': str(plan_path.resolve()),
            'mode': mode,
            'h2_count': 0,
            'config_checked': False,
            'errors': errors,
            'warnings': warnings,
            'medai_checked': bool(strict_medai),
            'medai_track': None,
        }

    # 1. Check H1 title & clean headings
    if not re.search(r'^#\s+\S+', text, re.M):
        errors.append('缺少一级标题（# 研究标题）')
    h2s = _extract_h2(text)
    if len(h2s) < 4:
        errors.append(f'二级主线章节过少（仅 {len(h2s)} 个），建议覆盖问题假设、数据划分、基线文献、方法实验、预算交接与风险限制')

    # 2. Core domain coverage
    joined_h2 = '\n'.join(h2s)
    for label, pat in CORE_SECTION_PATTERNS:
        if not re.search(pat, joined_h2, re.I) and not re.search(pat, text, re.I):
            errors.append(f'缺少核心内容模块: {label}')

    # 3. Scientific guardrails: anti-leakage, primary metric, baseline
    if not LEAKAGE_PATTERNS.search(text):
        errors.append('未说明患者/独立分组单位或防泄漏划分规则')
    if not METRIC_PATTERNS.search(text):
        errors.append('未明确主指标或主要终点')
    if not BASELINE_PATTERNS.search(text):
        warnings.append('未明显提及强基线或对照组，建议明确参照基线')

    # 4. Template placeholders & directory/prose pollution checks
    for token in TEMPLATE_PLACEHOLDERS:
        if token in text:
            errors.append(f'存在未清理的模板占位符: {token}')
    for token, msg in POLLUTION_PATTERNS:
        if token in text:
            errors.append(msg)

    # 5. Mode-specific checks (rolling vs converged)
    has_branches = bool(re.search(r'延伸分支|候选分支|分支\s*A|条件触发', text, re.I))
    if mode == 'rolling' and not has_branches:
        warnings.append('滚动探索期（rolling）建议保留“下一步延伸分支（条件触发）”，避免第 0 天预设单一僵化终局')
    if mode == 'converged' and re.search(r'^##\s+.*延伸分支', text, re.M):
        errors.append('最终定稿模式（converged）应移除“下一步延伸分支”探索节，只保留唯一最终路线')

    # 6. Check sibling 00_plan/ cleanliness if plan lives in 00_plan/
    if plan_path.parent.name == '00_plan':
        junk = [p.name for p in plan_path.parent.iterdir()
                if p.is_file() and ('draft' in p.name.lower() or p.suffix.lower() == '.json')]
        if junk:
            warnings.append(f'00_plan/ 中存在多余草案或 JSON 文件（建议移出以防目录污染）: {", ".join(sorted(junk))}')

    # 7. Optional cross-check with medimg-experiment v3 study-config.json
    config_checked = False
    if study_config_path is not None:
        if not study_config_path.is_file():
            errors.append(f'指定的 study-config.json 不存在: {study_config_path}')
        else:
            cfg = json.loads(study_config_path.read_text(encoding='utf-8-sig'))
            config_checked = True
            if cfg.get('schema_version') != 3:
                errors.append(f'study-config.json 须为 medimg-experiment v3（schema_version=3），当前为 {cfg.get("schema_version")}')
            pm_name = (cfg.get('primary_metric') or {}).get('name')
            if isinstance(pm_name, str) and pm_name.strip():
                if not re.search(re.escape(pm_name.strip()), text, re.I):
                    errors.append(f'study-config.json 的主指标 "{pm_name}" 未出现在计划书正文中')
            group_unit = (cfg.get('data') or {}).get('group_unit')
            if isinstance(group_unit, str) and group_unit.strip():
                if group_unit.lower() not in text.lower() and '患者' not in text and '病例' not in text:
                    warnings.append(f'建议在计划书中显式写出独立划分单位 "{group_unit}"')
            ref_id = cfg.get('reference')
            if isinstance(ref_id, str) and ref_id.strip() and ref_id.lower() not in text.lower():
                warnings.append(f'study-config.json 的参照基线条目 "{ref_id}" 未在计划书中显式命名')

    medai_checked = bool(strict_medai or _has_medai_anchor(text))
    medai_track = None
    if medai_checked:
        medai_track, medai_errors = _validate_medai_structure(text)
        errors.extend(medai_errors)

    return {
        'valid': not errors,
        'plan': str(plan_path.resolve()),
        'mode': mode,
        'h2_count': len(h2s),
        'config_checked': config_checked,
        'errors': errors,
        'warnings': warnings,
        'medai_checked': medai_checked,
        'medai_track': medai_track,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description='轻量检查医学科研滚动计划书的完整性、防泄漏要素与实验交接对齐')
    parser.add_argument('plan', type=Path, help='计划书 Markdown 路径（如 00_plan/project-plan.md）')
    parser.add_argument('--mode', choices=('rolling', 'converged'), default='rolling',
                        help='rolling=探索滚动期（默认）；converged=实验结束最终定稿')
    parser.add_argument('--study-config', type=Path, default=None,
                        help='可选：配套 medimg-experiment v3 study-config.json，校验口径对齐')
    parser.add_argument('--strict-medai', action='store_true',
                        help='强制启用 MedAI v2 结构校验（双轨定位、4 列对标卡、四轴单归属）')
    parser.add_argument('--output', type=Path, default=None, help='可选：将检查报告写入 JSON 文件')
    args = parser.parse_args(argv)

    try:
        report = validate_plan(
            args.plan,
            mode=args.mode,
            study_config_path=args.study_config,
            strict_medai=bool(args.strict_medai),
        )
    except Exception as exc:
        print(json.dumps({'valid': False, 'error': str(exc)}, ensure_ascii=False))
        return 2

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['valid'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
