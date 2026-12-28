"""Read-only prose diagnostics for Markdown sources or an assembled DOCX.

Counts locate passages to review; they never establish scientific meaning,
authorship, readability, or a required downward trend. Exit 1 means invalid
input, not that a frequency exceeded a suggested review threshold.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from style_check import _blocks, _sentences

WORD = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)?")
FAMILIES = {
    'scope': re.compile(r'\b(?:single|seeds?)\b', re.I),
    'inference': re.compile(r'\b(?:inferential|descriptive|descriptively|without|unresolved)\b', re.I),
    'discourse': re.compile(r'\b(?:alongside|whereas|rather\s+than|instead\s+of)\b', re.I),
}
FIGURE_GROUP = re.compile(r'\([^)]*\b(?:Fig(?:ure)?s?\.?|Tables?)\s+S?\d+[^)]*\)', re.I)
FIG_ENDING_RE = re.compile(r'\([^)]*\b(?:Fig(?:ure)?s?\.?|Tables?|PMID)\b[^)]*\)\s*[.!?]["\'”’)]*$', re.I)
TRAILING_PARTICIPLE_RE = re.compile(
    r',\s+(?:leaving|showing|indicating|reflecting|confirming|supporting|yielding|spanning|representing|distinguishing|separating|associating|requiring|underscoring|highlighting|demonstrating)\b',
    re.I,
)
INSTEAD_OF_RE = re.compile(r'\binstead\s+of\b', re.I)
SINGLE_EVAL_SEED_RE = re.compile(r'\bsingle\s+evaluated\s+seed\b', re.I)
WOULD_FUTURE_RE = re.compile(r'\bwould\s+(?:help|test|clarify|establish|determine|require|distinguish|improve|separate)\b', re.I)

# These are locator-only checks. They identify passages for a human editor and
# never become frequency thresholds or process failures.
NON_INFERENTIAL_RE = re.compile(r'\b(?:non[- ]inferential|noninferential|descriptive(?:ly)?|without\s+inferential)\b', re.I)
P_CI_RE = re.compile(
    r'\b(?:p\s*(?:value)?\s*[<=>]\s*0?\.\d+|p\s*[- ]?value\b|95\s*%\s*(?:ci|confidence\s+interval)|'
    r'95\s*%\s*confidence\s+interval|\bCI\s*(?:95\s*%|\(?\s*95\s*%\)?))', re.I)
DOUBLE_WITH_RE = re.compile(r'\bwith\b(?:\s+[^.!?;\n]{1,80}?)\s+\bwith\b', re.I)
UNCANNY_COLLOCATION_RE = re.compile(
    r'\b(?:admitted\s+an\s+exact\s+decomposition|values\s+indexed|near[- ]magnitude\s+reduction|'
    r'algebraic\s+property|separate\s+evaluations\s+assessed|evidence\s+boundaries)\b', re.I)
ZERO_INFO_DISCLAIMER_RE = re.compile(
    r'\b(?:these\s+findings|these\s+results|this\s+study)\b.{0,220}\b(?:evidence\s+boundaries|'
    r'retrospective\s+setting|should\s+be\s+interpreted\s+within|remain\s+empirical\s+questions)\b', re.I)


def _read_file(path):
    if path.suffix.casefold() == '.docx':
        with ZipFile(path) as package:
            root = ET.fromstring(package.read('word/document.xml'))
        ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
        paragraphs = []
        for para in root.findall('w:body/w:p', ns):
            text = ''.join(x.text or '' for x in para.findall('.//w:t', ns))
            if text.strip().casefold() in ('references', 'bibliography'):
                break
            paragraphs.append(text)
        return '\n\n'.join(paragraphs)
    if path.suffix.casefold() not in ('.md', '.txt'):
        raise ValueError('Expected Markdown, text, DOCX, or a manuscript source directory')
    return path.read_text(encoding='utf-8-sig')


def load_input(path):
    """English sources only for directories; DOCX tables are deliberately excluded."""
    path = Path(path)
    if path.is_dir():
        paths = sorted(path.rglob('*_EN.md'))
        if not paths:
            raise ValueError('No *_EN.md sources in manuscript directory')
        return {p.relative_to(path).as_posix(): _read_file(p) for p in paths}
    # A v20.docx and v22.docx are the same comparison unit despite their names.
    return {'document': _read_file(path)}


def _measure(documents):
    grams, singles, families = Counter(), Counter(), Counter()
    sentences, paragraphs, files = [], [], {}
    for name, text in documents.items():
        local = []
        for block, offset, _ in _blocks(text, name):
            words = 0
            for sentence, local_offset in _sentences(block):
                if not WORD.search(sentence):
                    continue
                tokens = [m[0].casefold() for m in WORD.finditer(sentence)]
                singles.update(tokens)
                for n in (3, 4, 5):
                    grams.update(' '.join(tokens[i:i+n]) for i in range(len(tokens)-n+1))
                for family, pattern in FAMILIES.items():
                    families[family] += len(pattern.findall(sentence))
                count = len(sentence.split())
                words += count
                local.append({'file': name, 'line': text.count('\n', 0, offset+local_offset)+1,
                              'words': count, 'figure_table_parentheses': len(FIGURE_GROUP.findall(sentence)),
                              'fig_ending': bool(FIG_ENDING_RE.search(sentence.strip())),
                              'trailing_participles': len(TRAILING_PARTICIPLE_RE.findall(sentence)),
                              'instead_of': len(INSTEAD_OF_RE.findall(sentence)),
                              'single_evaluated_seed': len(SINGLE_EVAL_SEED_RE.findall(sentence)),
                              'would_future': len(WOULD_FUTURE_RE.findall(sentence))})
            if words:
                paragraphs.append({'file': name, 'line': text.count('\n', 0, offset)+1, 'words': words})
        sentences.extend(local)
        files[name] = {'sentences': len(local), 'words': sum(s['words'] for s in local),
                       'short_sentences_under_12w': sum(s['words'] < 12 for s in local),
                       'over_35w_sentences': sum(s['words'] > 35 for s in local),
                       'fig_ending_sentences': sum(1 for s in local if s['fig_ending']),
                       'trailing_participles': sum(s['trailing_participles'] for s in local),
                       'instead_of': sum(s['instead_of'] for s in local),
                       'single_evaluated_seed': sum(s['single_evaluated_seed'] for s in local),
                       'would_future': sum(s['would_future'] for s in local),
                       'sha256': hashlib.sha256(text.encode('utf8')).hexdigest()}
    words = sum(s['words'] for s in sentences)
    metrics = {'words': words, 'sentences': len(sentences),
               'mean_sentence_words': words/len(sentences) if sentences else 0,
               'max_sentence_words': max((s['words'] for s in sentences), default=0),
               'max_paragraph_words': max((p['words'] for p in paragraphs), default=0),
               'short_sentences_under_12w': sum(s['words'] < 12 for s in sentences),
               'over_35w_sentences': sum(s['words'] > 35 for s in sentences),
               'figure_table_parentheses': sum(s['figure_table_parentheses'] for s in sentences),
               'fig_ending_sentences': sum(1 for s in sentences if s['fig_ending']),
               'trailing_participles': sum(s['trailing_participles'] for s in sentences),
               'instead_of': sum(s['instead_of'] for s in sentences),
               'single_evaluated_seed': sum(s['single_evaluated_seed'] for s in sentences),
               'would_future': sum(s['would_future'] for s in sentences),
               'families': {f: {'count': families[f], 'per_1000_words': 1000*families[f]/words if words else 0}
                            for f in FAMILIES}}
    return {'metrics': metrics, 'files': files, 'ngrams': grams, 'terms': singles,
            'sentence_metrics': sentences, 'paragraph_metrics': paragraphs}


def _locator(level, rule, name, text, offset, context, hint, **extra):
    """Build a stable, human-review locator without assigning semantic verdicts."""
    row = {
        'level': level,
        'rule': rule,
        'file': name,
        'line': text.count('\n', 0, offset) + 1,
        'context': context[:240],
        'hint': hint,
    }
    row.update(extra)
    return row


def _diagnose_locators(documents):
    """Locate four high-value prose patterns for human review.

    Each row is INFO by design. The checks do not decide whether a result is
    inferential, whether a CI supports a claim, or whether a sentence must be
    removed.
    """
    findings = []
    for name, text in documents.items():
        for paragraph_index, (block, offset, _section) in enumerate(_blocks(text, name), 1):
            if not block.strip():
                continue
            base = {'paragraph': paragraph_index}
            if NON_INFERENTIAL_RE.search(block) and P_CI_RE.search(block):
                findings.append(_locator(
                    'INFO', 'non-inferential-statistical-contradiction', name, text, offset, block,
                    '同段同时出现 non-inferential/描述性措辞与 P 值或 95% CI；人工核对推断状态、统计结果及主张范围，不自动改写。',
                    **base,
                ))
            if DOUBLE_WITH_RE.search(block):
                findings.append(_locator(
                    'INFO', 'double-with-chain', name, text, offset, block,
                    '连续 with 链仅作可读性定位；人工判断是否可拆为直接主谓句，保留必要限定和证据。',
                    **base,
                ))
            for match in UNCANNY_COLLOCATION_RE.finditer(block):
                findings.append(_locator(
                    'INFO', 'uncanny-collocation', name, text, offset + match.start(), block,
                    '疑似不自然搭配；人工按原始科学含义改回直接表达，不删除或缩小结果。',
                    phrase=match.group(0), **base,
                ))
            paragraph_sentences = [sentence for sentence, _ in _sentences(block) if sentence.strip()]
            if paragraph_sentences:
                tail = paragraph_sentences[-1]
                if ZERO_INFO_DISCLAIMER_RE.search(tail):
                    findings.append(_locator(
                        'INFO', 'zero-information-disclaimer-tail', name, text, offset, tail,
                        '段末免责句可能没有新增信息；人工核对是否承载真实局限或证据边界，只有零信息时才合并或删除。',
                        tail=tail, **base,
                    ))
    return findings


def analyze(documents, previous=None, allow_terms=(), min_occurrences=9, top=30):
    if min_occurrences < 2 or top < 1:
        raise ValueError('Review frequency must be >=2 and top count must be positive')
    allowed = {' '.join(WORD.findall(t.casefold())) for t in allow_terms}
    current = _measure(documents)
    findings = []
    locator_findings = _diagnose_locators(documents)
    findings.extend(locator_findings)
    ranked = sorted(current['ngrams'].items(), key=lambda x: (-x[1], -len(x[0].split()), x[0]))
    ngrams = [{'phrase': p, 'count': c, 'term_allowlisted': p in allowed} for p, c in ranked[:top]]
    for phrase, count in ranked:
        if count >= min_occurrences and phrase not in allowed:
            findings.append({'level': 'INFO', 'rule': 'repeated-phrase', 'phrase': phrase, 'count': count,
                             'hint': 'Read its uses together; a technical term or necessary scope may legitimately repeat.'})
    comparison = None
    if previous is not None:
        shared = sorted(documents.keys() & previous.keys())
        comparison = {'added_files': sorted(documents.keys()-previous.keys()),
                      'removed_files': sorted(previous.keys()-documents.keys()), 'compared_files': shared}
        if comparison['added_files'] or comparison['removed_files']:
            findings.append({'level': 'INFO', 'rule': 'comparison-inventory',
                             'hint': 'Growth/density comparisons use matching files only; inspect inventory changes separately.'})
        before = _measure({k: previous[k] for k in shared})
        after = _measure({k: documents[k] for k in shared})
        growth = []
        for kind in ('terms', 'ngrams'):
            for phrase, count in after[kind].items():
                old = before[kind].get(phrase, 0)
                if count >= min_occurrences and count > 3*old and phrase not in allowed:
                    row = {'level': 'INFO', 'rule': 'phrase-growth', 'phrase': phrase,
                           'before': old, 'after': count, 'ratio': count/old if old else None,
                           'hint': 'Check new content, technical terminology and substituted boilerplate; growth is not a failure.'}
                    growth.append(row)
        growth.sort(key=lambda r: (-r['after'], r['phrase']))
        findings.extend(growth[:top])
        comparison['metrics_before'] = before['metrics']
        comparison['metrics_after'] = after['metrics']
        for family in FAMILIES:
            old = before['metrics']['families'][family]['per_1000_words']
            new = after['metrics']['families'][family]['per_1000_words']
            if shared and new > old:
                findings.append({'level': 'INFO', 'rule': 'family-density-change', 'family': family,
                                 'before': old, 'after': new,
                                 'hint': 'Inspect whether added scope is necessary. These lexical families are not equivalent hedges.'})
    return {'schema_version': 1, 'diagnostic_only': True,
            'method': 'Prose blocks, abbreviation-aware sentences, whitespace words; 3-5-word n-grams reset at sentence/file boundaries. DOCX top-level paragraphs exclude bibliography and tables. Family hits count words/phrases, not semantic qualifications.',
            'metrics': current['metrics'], 'files': current['files'], 'ngrams': ngrams,
            'sentence_metrics': current['sentence_metrics'], 'paragraph_metrics': current['paragraph_metrics'],
            'comparison': comparison, 'findings': findings, 'locators': locator_findings,
            'boundary': 'No authorship, scientific-equivalence, editorial acceptance, or required decline in word density is inferred.'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--previous', type=Path)
    parser.add_argument('--allow-term', action='append', default=[])
    parser.add_argument('--min-occurrences', type=int, default=9)
    parser.add_argument('--top', type=int, default=30)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.report and (args.report.resolve() == args.input.resolve()
                            or (args.previous and args.report.resolve() == args.previous.resolve())
                            or (args.input.is_dir() and args.report.resolve().is_relative_to(args.input.resolve()))
                            or (args.previous and args.previous.is_dir() and args.report.resolve().is_relative_to(args.previous.resolve()))):
            raise ValueError('Diagnostic output must be outside both manuscript inputs')
        result = analyze(load_input(args.input), load_input(args.previous) if args.previous else None,
                         args.allow_term, args.min_occurrences, args.top)
        result['inputs'] = {'current': str(args.input), 'previous': str(args.previous) if args.previous else None}
        content = json.dumps(result, ensure_ascii=False, indent=2)+'\n'
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(content, encoding='utf8')
        print(content)
        return 0
    except (OSError, ValueError, BadZipFile, ET.ParseError, KeyError) as exc:
        print(json.dumps({'errors': [str(exc)]}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
