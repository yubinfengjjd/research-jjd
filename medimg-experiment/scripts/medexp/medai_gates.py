"""MedAI review-innovation & evidence-closure helpers for medimg-experiment (v3).

Provides backward-compatible validation and reporting for:
  - Step 1.5 validation-only baseline failure autopsy (val_error_autopsy.md)
    and 4-tuple route revision bindings (change -> failure mode -> target val
    subgroup -> single innovation axis).
  - Ablation claim-control strong bindings (module, loss/training, augmentation
    or preprocessing with downgrade to engineering_preprocessing, clinical_validation).
  - Validation-only pre-freeze Editorial-QA E1.5 completeness brief (zero-touch
    on locked test set).
  - Contribution-to-Evidence Map for downstream Viz-Director and SCI-Writer.
"""
from __future__ import annotations

import copy
import html
from pathlib import Path
import re

from .common import GateError, number, require, safe_path, sha256_file
from . import stats

CANONICAL_AXES = ('problem', 'data', 'method', 'clinical_validation')
AXIS_LABELS = {
    'problem': '问题轴 (problem)',
    'data': '数据轴 (data)',
    'method': '方法轴 (method)',
    'clinical_validation': '临床验证轴 (clinical_validation)',
}
_AXIS_ALIASES = {
    'problem': 'problem',
    'problem_axis': 'problem',
    '问题': 'problem',
    '问题轴': 'problem',
    'data': 'data',
    'data_axis': 'data',
    '数据': 'data',
    '数据轴': 'data',
    'method': 'method',
    'method_axis': 'method',
    '方法': 'method',
    '方法轴': 'method',
    'clinical_validation': 'clinical_validation',
    'clinical_validation_axis': 'clinical_validation',
    'clinical': 'clinical_validation',
    'clinical_axis': 'clinical_validation',
    '临床验证': 'clinical_validation',
    '临床验证轴': 'clinical_validation',
    '临床': 'clinical_validation',
}
_MULTI_AXIS_SPLIT_RE = re.compile(r'[+&/、,，;；|]|(?:\s+(?:and|or)\s+)|双轴|多轴|同时|兼属|与|及|和', re.I)

CLAIM_TYPES = (
    'module',
    'loss_or_training',
    'augmentation_or_preprocessing',
    'engineering_preprocessing',
    'clinical_validation',
    'none',
)
MEDAI_TRACKS = ('Track M', 'Track C', 'Track MC')

_AUTOPSY_PLACEHOLDERS = (
    '{待填',
    '[TODO:',
    '待填写',
    '{study_id}',
    '{baseline_entry}',
)
_AUTOPSY_VAL_RE = re.compile(r'验证集|\bval(?:idation)?\b', re.I)
_AUTOPSY_FAILURE_RE = re.compile(
    r'失效模式|错误模式|误判模式|高发失效|高发错误|failure\s*mode|error\s*mode|error\s*pattern',
    re.I,
)
_AUTOPSY_SUBGROUP_RE = re.compile(
    r'难例子群|难例|子群|亚组|困难样本|hard\s*(?:case|sample|subgroup)|subgroup|stratum',
    re.I,
)
_SPLIT_FIELD_LINE_RE = re.compile(
    r'^\s*(?:[-*+]\s*)?'
    r'(?:数据分集|评估分集|分析分集|来源分集|数据来源分集'
    r'|split|source[\s_-]?split|data[\s_-]?split|eval(?:uation)?[\s_-]?split)'
    r'\s*[:：]\s*(.+?)\s*$',
    re.I,
)

# Layer 1: Closed finite canonical whitelist for explicit data-split fields (no free-form prose).
_CANONICAL_PURE_VAL_SPLITS = frozenset({
    'val',
    'valid',
    'validation',
    'validation set',
    'val set',
    'validation split',
    'val split',
    'validation-only',
    'val-only',
    'validation only',
    'val only',
    '验证集',
    '纯验证集',
    '仅验证集',
    '正式验证集',
    '独立验证集',
    '内部验证集',
})
_CANONICAL_ZH_ZERO_TOUCH_MODIFIERS = (
    '零触碰锁定测试集',
    '未使用锁定测试集',
    '没有使用锁定测试集',
    '未触碰锁定测试集',
    '没有触碰锁定测试集',
    '零触碰测试集',
    '未使用测试集',
    '没有使用测试集',
    '未触碰测试集',
    '没有触碰测试集',
    '仅验证集, 零触碰锁定测试集',
    '仅基于验证集, 零触碰锁定测试集',
    '仅验证集, 未使用锁定测试集',
    '仅验证集, 没有使用锁定测试集',
)
_CANONICAL_EN_ZERO_TOUCH_MODIFIERS = (
    'locked test untouched',
    'locked test set untouched',
    'zero-touch locked test',
    'zero-touch locked test set',
    'test set untouched',
    'test set not used',
    'locked test not used',
    'locked test set not used',
)
_CANONICAL_SPLIT_WHITELIST = frozenset(
    set(_CANONICAL_PURE_VAL_SPLITS)
    | {
        f'{head} ({mod})'
        for head in (
            '验证集', '纯验证集', '仅验证集', '正式验证集', '独立验证集',
            '内部验证集', '仅基于验证集', 'val', 'valid', 'validation',
        )
        for mod in _CANONICAL_ZH_ZERO_TOUCH_MODIFIERS
    }
    | {
        f'{head}, {mod}'
        for head in (
            '验证集', '纯验证集', '仅验证集', '正式验证集', '独立验证集',
            '内部验证集', '仅基于验证集', 'val', 'valid', 'validation',
        )
        for mod in _CANONICAL_ZH_ZERO_TOUCH_MODIFIERS
    }
    | {
        f'{head} ({mod})'
        for head in (
            'val', 'valid', 'validation', 'val set', 'validation set',
            'val split', 'validation split', 'val only', 'val-only',
            'validation only', 'validation-only',
        )
        for mod in _CANONICAL_EN_ZERO_TOUCH_MODIFIERS
    }
    | {
        f'{head}, {mod}'
        for head in (
            'val', 'valid', 'validation', 'val set', 'validation set',
            'val split', 'validation split', 'val only', 'val-only',
            'validation only', 'validation-only',
        )
        for mod in _CANONICAL_EN_ZERO_TOUCH_MODIFIERS
    }
)
_SPLIT_QUOTE_CHARS_RE = re.compile(r'["\'“”‘’「」『』]')
_PURE_SAMPLE_COUNT_PAREN_RE = re.compile(
    r'\s*\(\s*(?:n\s*=\s*\d+|共\s*\d+\s*(?:例|病例|样本)|\d+\s*(?:例|病例|样本|cases?|samples?|patients?))\s*\)',
    re.I,
)

# Layer 2: Full-sentence default-deny zero-touch allowlist across the entire autopsy document.
# Sentences are split ONLY at full sentence boundaries (NEVER at commas) so cross-comma
# subject omission, contrast clauses, and pronoun back-references cannot escape.
_MAX_NEG_TO_MATCH_GAP = 14
_SENTENCE_SPLIT_RE = re.compile(
    r'[。！？!?；;]+|(?<![0-9A-Za-z_])\.(?=\s|$)|(?<=[A-Za-z0-9])\.(?=\s+[A-Z\u4e00-\u9fff]|$)'
)
_BODY_TEST_MENTION_RE = re.compile(
    r'(?:锁定|留出|留存|最终|配对|独立|外部|内部|盲法){0,2}测试的?(?:集|分集|子集|数据集|样本|病例|患者|队列|数据|标签|预测(?:结果)?|错例|概率|指标|结果|得分|分数|性能|表现|误差|损失|准确率|AUC|AUROC|AUPRC|Dice|IoU|HD95|F1|BACC)'
    r'(?:(?:中的?|的)?(?:样本|病例|患者|数据|标签|预测(?:结果)?|错例|概率|分布|指标|结果|得分|分数|性能|表现|误差|损失|信息))?'
    r'|锁定测试'
    r'|锁测(?:集|分集|子集|样本|病例|患者|队列|数据|标签|预测(?:结果)?|概率|分布|指标|结果)?'
    r'|留出(?:队列|集|分集|子集|数据集|病例|样本|患者|数据|指标|结果|得分|分数|性能|表现|误差|损失|预测(?:结果)?|概率|标签|错例|准确率|AUC|AUROC|AUPRC|Dice|IoU|HD95|F1|BACC)'
    r'|(?<![a-z0-9_])(?:'
    r'(?:(?:locked|held[- ]?out|hold[- ]?out|holdout|final|external|internal|independent|blinded|paired)[_ -]+){0,2}'
    r'test(?:ing)?[_ -]+(?:'
    r'set|split|cohort|subset|dataset|folds?|cases?|samples?|patients?|subjects?|data|labels?'
    r'|predictions?|preds?|outputs?|logits?|probs?|probabilities|metrics?'
    r'|auc|auroc|auprc|dice|iou|hd95|f1|bacc|accuracy|acc|sensitivity|specificity|precision|recall|c[- ]?index|rmse|mae|loss(?:es)?|scores?|performance|results?|errors?|failures?'
    r')(?:[_ -]+(?:set|split|cohort|subset|dataset|folds?|cases?|samples?|patients?|subjects?|data|labels?|predictions?|preds?|outputs?|logits?|probs?|probabilities|scores?|results?|metrics?|distribution))?'
    r'|(?:locked|held[- ]?out|hold[- ]?out|holdout)[_ -]?test\b'
    r'|(?:held[- ]?out|hold[- ]?out|holdout)[_ -]+(?:'
    r'cohort|set|split|subset|data|dataset|folds?|cases?|patients?|samples?|subjects?|labels?'
    r'|predictions?|preds?|outputs?|logits?|probs?|probabilities|metrics?'
    r'|auc|auroc|auprc|dice|iou|hd95|f1|bacc|accuracy|acc|sensitivity|specificity|precision|recall|c[- ]?index|rmse|mae|loss(?:es)?|scores?|performance|results?|errors?|failures?'
    r')'
    r')(?![a-z0-9_])',
    re.I,
)
# Statistical/software test prefixes; bare "paired"/"unpaired" is excluded so "paired test set/predictions/outputs/scores"
# is never swallowed (paired t-test / paired Wilcoxon / paired permutation / paired bootstrap / paired statistical test
# still match via the inner test-type token, and "paired test p-value" does not match _BODY_TEST_MENTION_RE).
_STAT_TEST_PREFIX_EN_RE = re.compile(
    r'(?:\b(?:wilcoxon(?:\'?s)?(?:\s+signed[- ]?rank|\s+rank[- ]?sum)?|delong(?:\'?s)?|mcnemar(?:\'?s)?|fisher(?:\'?s)?(?:\s+exact)?'
    r'|chi[- ]?square(?:d)?|log[- ]?rank|permutation|bootstrap'
    r'|mann[- ]?whitney(?:\s+u)?|kruskal[- ]?wallis|kolmogorov[- ]?smirnov|shapiro[- ]?wilk'
    r'|student(?:\'?s)?|two[- ]?sided|one[- ]?sided|statistical|hypothesis|exact|signed[- ]?rank|rank[- ]?sum'
    r'|significance|sanity|unit|smoke|integration|functional|compatibility|e2e|end[- ]?to[- ]?end|regression|t|u|z|f)[-\s]+)$',
    re.I,
)
# Explicit dataset or model-prediction suffixes after test(ing) NEVER qualify for statistical/software test exemption.
_TEST_DATASET_OR_PRED_SUFFIX_EN_RE = re.compile(
    r'^test(?:ing)?[_ -]+(?:'
    r'set|split|cohort|subset|dataset|folds?|data|cases?|patients?|samples?|subjects?|labels?'
    r'|predictions?|preds?|outputs?|logits?|probs?|probabilities|scores?'
    r')(?![a-z0-9_])',
    re.I,
)
_STAT_TEST_PREFIX_ZH_RE = re.compile(
    r'(?:单元|冒烟|集成|回归|压力|接口|功能|兼容|统计|假设|显著性)\s*$'
)
_TEST_DATASET_OR_PRED_SUFFIX_ZH_RE = re.compile(
    r'^测试的?(?:集|分集|子集|数据集|队列|数据|样本|病例|患者|标签|预测(?:结果)?|概率|错例)'
)
_VAL_HOLDOUT_PREFIX_EN_RE = re.compile(r'\bval(?:id(?:ation)?)?[\s-]+$', re.I)
_VAL_HOLDOUT_PREFIX_ZH_RE = re.compile(r'验证(?:集|分集|队列)?\s*$')
_HOLDOUT_NOUN_EN_RE = re.compile(
    r'\b(?:held[- ]?out|hold[- ]?out|holdout)[_ -]+'
    r'(?:cohort|set|split|subset|data|dataset|folds?|cases?|patients?|samples?|subjects?)\b',
    re.I,
)
_HOLDOUT_NOUN_ZH_RE = re.compile(r'留出(?:队列|集|分集|子集|数据集|病例|样本|患者|数据)')
_VAL_HOLDOUT_INNER_VAL_RE = re.compile(r'\b(?:validation|valid|val)\b|验证', re.I)
_VAL_HOLDOUT_INNER_FORBID_RE = re.compile(
    r'\b(?:test(?:ing)?|not|no|non|without|except|other\s+than|rather\s+than|instead\s+of|excluding|unlike)\b'
    r'|测试|锁测|非|不是|并非|而非|不含|除',
    re.I,
)
_VAL_HOLDOUT_SUFFIX_EN_PAREN_RE = re.compile(r'^\s*[\(（]([^\)）\r\n]{1,80})[\)）]')
_VAL_HOLDOUT_SUFFIX_EN_APPOS_RE = re.compile(
    r'^\s*(?:,\s*(?:i\.e\.?,?\s*|namely,?\s*|that\s+is,?\s*)?|[—–]\s*)'
    r'(?:(?:our|the|this|an?|internal|local|development|dev)\s+){0,2}'
    r'(?:validation|valid|val)[_ -]+(?:set|split|cohort|subset|dataset|folds?|group|data|cases?|samples?|patients?)\b'
    r'(?!\s*(?:and|&|or|\+|/|plus|with)\s*(?:the\s+)?(?:(?:locked|held[- ]?out|hold[- ]?out|holdout|final|external|internal|independent|blinded|paired)[_ -]+)?test\b)',
    re.I,
)
_VAL_HOLDOUT_SUFFIX_ZH_PAREN_RE = re.compile(r'^\s*[（\(]([^）\)\r\n]{1,60})[）\)]')
_VAL_HOLDOUT_SUFFIX_ZH_APPOS_RE = re.compile(
    r'^\s*[，,]\s*(?:即|也就是|亦即)?\s*(?:本|该|我方|内部|正式|纯|独立)?'
    r'验证(?:集|分集|队列|子集|数据集|数据)'
    r'(?!\s*(?:和|与|及|、|\+|/|以及)\s*(?:锁定|留出|留存|最终|配对|独立|外部|内部|盲法)?(?:测试|锁测))'
)
_LOCAL_HARD_BOUNDARY_RE = re.compile(
    r'[,，.。;；:：!！?？()（）\[\]【】/|+&、\n\r\t]+'
    r'|只是|但是|但|却|不过|然而|而(?!非)|同时|并且|而且|以及|外加|另外|除了'
    r'|\b(?:only|but|however|yet|while|whereas|except|besides|and|plus|also)\b',
    re.I,
)
_ZH_ACTION_VERB_CORE = (
    r'触碰|接触|碰|使用|用|采用|纳入|包含|含|涵盖|基于|读取|读入|涉及|混入|混用|动用|加做|加入|加上'
    r'|合并|混合|统计|分析|派生|评估|评测|查看|检查|抽取|挑选|参考|依赖|借鉴|参与|访问|泄露|泄漏|看'
)
_LOCAL_ZERO_TOUCH_NEG_RE = re.compile(
    rf'零(?:触碰|接触|使用|涉及|泄漏|泄露)'
    rf'|(?:未(?:曾|经)?|不(?:得|可|会|再|应|准)?|没有|没|并未|并不)'
    rf'(?:{_ZH_ACTION_VERB_CORE})(?:或(?:{_ZH_ACTION_VERB_CORE}))?'
    rf'|(?:禁止|严禁|绝不|决不|杜绝)(?:(?:{_ZH_ACTION_VERB_CORE})(?:或(?:{_ZH_ACTION_VERB_CORE}))?)?'
    rf'|无(?:触碰|接触|使用|纳入|包含|涉及|混入|读取|查看|访问|依赖)'
    rf'|没有任何\s*$'
    rf'|排除|剔除|屏蔽|隔离|勿碰|不沾|避开|而非'
    rf'|\bzero[- ]?touch\b|\buntouched\b|\bunused\b'
    rf'|\bexclud(?:e[ds]?|ing)\b|\bforbid(?:den|s)?\b|\bprohibit(?:ed|s)?\b'
    rf'|\bwithout\s+(?:touch(?:ing)?|using|use\s+of|including|access(?:ing)?|reading|evaluating|checking|inspecting|sampling|consulting|referring\s+to|relying\s+on)\b'
    rf'|\bwithout\s+(?:any\s+|the\s+)?$'
    rf'|\b(?:did\s+not|do\s+not|does\s+not|will\s+not|shall\s+not|must\s+not|can\s*not|cannot|not|never)'
    rf'\s+(?:touch(?:ed|ing)?|use[ds]?|using|includ(?:e[ds]?|ing)|bas(?:e[ds]?|ing)|deriv(?:e[ds]?|ing)'
    rf'|comput(?:e[ds]?|ing)|evaluat(?:e[ds]?|ing)|access(?:ed|ing)?|read(?:ing)?|mix(?:ed|ing)?'
    rf'|combin(?:e[ds]?|ing)|involv(?:e[ds]?|ing)|inspect(?:ed|ing)?|check(?:ed|ing)?|sampl(?:e[ds]?|ing)'
    rf'|analy[sz](?:e[ds]?|ing)|view(?:ed|ing)?|look(?:ed|ing)?(?:\s+at)?|rely(?:ing)?(?:\s+on)?)\b'
    rf'|\bnot\s+used\b|\bnot\s+touch(?:ed)?\b'
    rf'|\bno\s+(?:(?:touch(?:ing)?|use|usage|access|leakage|contamination|evaluation|data|metrics?|labels?|predictions?|samples?|cases?)\s+(?:of|to|from|on|in|for)\s+)?(?:the\s+|any\s+)?$'
    rf'|\bnon-$',
    re.I,
)
# Condition (a): Double negation and syntactic reversed-exclusion negation across the ENTIRE logical paragraph.
_SENTENCE_DOUBLE_OR_REVERSED_NEG_RE = re.compile(
    r'(?:不是|并非|并不是|绝非|不算|不属于|不能说|未尝|未必|没有|没|非)\s*'
    r'(?:没有|没|未(?:曾|经)?|不(?:得|可|会|再|应|是)?|零|无)'
    r'|不得不|不能不|免不了'
    r'|(?:解除|打破|放弃|取消)[^。！？!?；;\r\n]{0,12}(?:隔离|锁定|屏蔽)'
    r'|\b(?:not|never|hardly|scarcely|rarely|no\s+longer)\s+'
    r'(?:unused|untouched|zero[- ]?touch|without|unaccessed|unseen|excluded|isolated|non[- ]?test|not\b|never\b|no\b)'
    r'|\bunexcluded\b',
    re.I,
)
_CLAUSE_SPLIT_RE = re.compile(r'[,，.。;；:：!！?？\r\n]+')
_ZH_EXCLUSION_VERB_RE = re.compile(
    r'排除|剔除|移除|滤除|舍弃|屏蔽|隔离|避开|去除|删去|去掉|剥离|分离|剔出|移出|过滤(?:掉)?'
)
_ZH_NEG_OR_FAIL_TRIGGER_RE = re.compile(
    r'(?:并未|并不|未能|没能|未曾|未经|不曾|不会|不能|不再|不是|不要|不得|不可|无法|难以|难于|尚未|还未|还没|没有|未|没|失败'
    r'|不(?!(?:同|平衡|规则|均匀|确定|清楚|清晰|稳定|一致|足|良|明|典型|明显|对称|连续|可逆|可行|同源)))'
)
_ZH_INDEP_ZERO_TOUCH_VP_COORD_RE = re.compile(
    rf'(?:{_ZH_ACTION_VERB_CORE})[^,，.。;；!！?？\r\n]{{0,24}}(?:且|并且|而且|并|以及|同时|亦|也)'
)
_ZH_INDEP_ZERO_TOUCH_VP_DONE_RE = re.compile(
    rf'(?:{_ZH_ACTION_VERB_CORE})[^,，.。;；!！?？\r\n]{{0,12}}(?:已|已经|均已|都已)'
)
_ZH_POST_EXCLUSION_FAIL_RE = re.compile(
    r'(?:排除|剔除|移除|滤除|屏蔽|隔离|去除|剥离)[^,，.。;；!！?？\r\n]{0,20}(?:失败|未成功|不成功|没成功|未完成|没完成|无效|落空)'
)
_EN_EXCLUSION_VERB_RE = re.compile(
    r'\b(?:exclud(?:e[ds]?|ing)|remov(?:e[ds]?|ing)|omit(?:ted|ting|s)?|drop(?:ped|ping|s)?'
    r'|filter(?:ed|ing|s)?(?:\s+out)?|isolat(?:e[ds]?|ing)|withhold(?:ing)?|withheld'
    r'|hold(?:ing)?\s+out|held\s+out|separat(?:e[ds]?|ing)|eliminat(?:e[ds]?|ing)|strip(?:ped|ping|s)?)\b',
    re.I,
)
_EN_NEG_OR_FAIL_TRIGGER_RE = re.compile(
    r"\b(?:did\s+not|do\s+not|does\s+not|was\s+not|were\s+not|is\s+not|are\s+not"
    r"|has\s+not|have\s+not|had\s+not|can\s+not|could\s+not|would\s+not|should\s+not"
    r"|didn'?t|doesn'?t|don'?t|wasn'?t|weren'?t|isn'?t|aren'?t|hasn'?t|haven'?t|hadn'?t"
    r"|can'?t|cannot|couldn'?t|wouldn'?t|shouldn'?t"
    r"|fail(?:ed|s|ing)?|unable|unsuccessfully|without|never|not|no|hardly|scarcely|rarely)\b",
    re.I,
)
_EN_INDEP_ZERO_TOUCH_VP_COORD_RE = re.compile(
    r'\b(?:touch(?:ed|ing)?|use[ds]?|using|includ(?:e[ds]?|ing)|access(?:ed|ing)?|read(?:ing)?'
    r'|evaluat(?:e[ds]?|ing)|inspect(?:ed|ing)?|check(?:ed|ing)?|sampl(?:e[ds]?|ing)|view(?:ed|ing)?'
    r'|mix(?:ed|ing)?|involv(?:e[ds]?|ing))\b[^,.;:!?\r\n]{0,36}\b(?:and|&)\b',
    re.I,
)
_EN_SUBORD_BOUNDARY_RE = re.compile(r'\b(?:because|since)\b', re.I)
# Condition (b): Contrast / restriction / exception conjunctions anywhere in the sentence.
_SENTENCE_CONTRAST_CONJ_RE = re.compile(
    r'但是|但|不过|然而|只是|而是|却|除了|除[^\r\n。！？!?；;]{0,20}(?:外|以外|之外)'
    r'|只用于|仅用于|只作|仅作|只用作|仅用作|只作为|仅作为|只用来|仅用来|只针对|仅针对|只供|仅供'
    r'|\b(?:but|however|except|rather\s+than|instead(?:\s+of)?|yet|although|though|while|whereas)\b',
    re.I,
)
_ZH_RESTRICTIVE_CHAR_RE = re.compile(r'(?<![未不没无])(?:只|仅)')
_ZH_RESTRICTIVE_VAL_OK_RE = re.compile(
    r'^(?:限|基于|来自|源于|来源于|取自|抽自|使用|采用|在|对|针对)?\s*(?:纯|正式|独立|内部)?(?:验证集|验证分集|验证|val(?:id(?:ation)?)?\b)',
    re.I,
)
_EN_ONLY_PRE_VAL_OK_RE = re.compile(
    r'(?:^|[\s(\[（])val(?:id(?:ation)?)?(?:\s*(?:set|split|cohort))?[\s-]+$',
    re.I,
)
_EN_ONLY_POST_VAL_OK_RE = re.compile(
    r'^(?:\s+(?:on|from|using|with|based\s+on|in))?\s+(?:the\s+)?val(?:id(?:ation)?)?\b',
    re.I,
)
# Condition (c): Narrow stage-only or object-only negation (e.g. "not for training" / "test labels").
_SENTENCE_NARROW_SCOPE_NEG_RE = re.compile(
    r'(?:(?:做|用于|用来|参与|进行|上|中|内)(?:任何|模型|网络|权重|参数)?训练|训练阶段|模型训练'
    r'|(?:测试集|锁测)(?:的)?训练|拟合|微调|反向传播|梯度更新|权重更新|参数更新'
    r'|(?:锁定|留出|留存)?(?:测试集|测试分集|锁测)(?:的)?(?:标签|真值))'
    r'|\b(?:(?:for|in|during)\s+(?:any\s+|model\s+|network\s+)?training|train(?:ed|ing)?\s+(?:on|with|using)'
    r'|model\s+training|training\s+(?:phase|stage|only)|fit(?:ted|ting)?\s+(?:on|with|to)'
    r'|fine[- ]?tun(?:e[ds]?|ing)|backprop(?:agation)?|gradient\s+updates?|weight\s+updates?'
    r'|(?:locked|held[- ]?out|holdout)?\s*test(?:\s+set)?\s+(?:labels?|ground[- ]?truth|gt))\b',
    re.I,
)
# Condition (d): Affirmative usage / tuning / selection / calibration / distribution predicates.
_SENTENCE_AFFIRMATIVE_USE_RE = re.compile(
    r'阈值|筛选|调参|超参|选模|模型选择|权重选择|选择|校准|概率分布|预测分布|误差分布|统计分布'
    r'|分位数|归一化|标准化|截断值|切点|工作点|汇总|后处理|集成权重|早停'
    r'|(?<![未不没无])(?<!没有)(?<!并未)(?<!并不)(?<!绝不)(?<!禁止)(?<!严禁)(?<!零)'
    r'(?:用于|用来|用作|作为参考|参考了|使用了|采用了|读取了|查看了|检查了|抽取了|挑选了|统计了|分析了|评估了|测得了|计算了|跑了|运行于|运行了|纳入了|包含了|混入了|混用了|加做|外加|补充了|附带了|利用了|借鉴了|依据|凭借|顺便看|看了一眼|看了'
    r'|(?:用|使用|采用|参考|查看|读取|抽取|分析|统计|复核|评估|汇总|计算|检查|利用|借助|基于|取|看|读)\s*(?:其|该|它|上述|前者))'
    r'|\b(?:threshold(?:s|ing)?|tun(?:e[ds]?|ing)|hyperparam(?:eter)?s?|calibrat(?:e[ds]?|ing|ion)'
    r'|select(?:ed|ing|ion)?|distribut(?:ions?|ed)|quantiles?|normaliz(?:e[ds]?|ing|ation)'
    r'|standardiz(?:e[ds]?|ing|ation)|cutoffs?|operating\s+points?|post[- ]?process(?:ed|ing)?'
    r'|early\s+stopping|summariz(?:e[ds]?|ing)|aggregat(?:e[ds]?|ing)|pick(?:ed|ing)?)\b'
    r'|(?<!\bnot\s)(?<!\bnever\s)(?<!\bwithout\s)(?<!\bno\s)\b(?:'
    r'(?:was|were|is|are|be|been)\s+(?:used|accessed|read|evaluated|checked|inspected|analy[sz]ed|included|mixed|sampled|reviewed)'
    r'|used\s+(?:it|them|its|their|for|to|as|in|on)|using\s+(?:it|them|its|their|the\s+locked|locked|test)'
    r'|(?:inspect(?:ed|ing)?|check(?:ed|ing)?|analy[sz](?:e[ds]?|ing)|review(?:ed|ing)?|comput(?:e[ds]?|ing)|evaluat(?:e[ds]?|ing)|refer(?:red|ring)?\s+to|rely(?:ing)?\s+on)\s+(?:it|them|its|their)'
    r'|inspected|evaluated\s+on|computed\s+(?:on|from)|derived\s+from|sampled\s+from'
    r'|drawn\s+from|extracted\s+from|collected\s+from|audited\s+on'
    r'|based\s+on\s+(?:the\s+)?(?:locked|held[- ]?out|holdout)?\s*test)\b',
    re.I,
)
_CONTRAST_START_RE = re.compile(
    r'^(?:但是|但|不过|然而|只是|而是|却|除了|除'
    r'|(?:but|however|yet|whereas|while|although|though|except|instead|rather\s+than|nevertheless|nonetheless)\b)',
    re.I,
)
_META_KV_HEADER_RE = re.compile(
    r'^(?:'
    r'(?:补充说明|说明|声明|备注|附注|注意|注|结论|总结|摘要|概述|背景|方法|数据源|数据来源|来源'
    r'|课题\s*ID|基线条目|基线运行|总体基线验证指标|引用记录|运行记录|失效模式|难例子群|FM-\d+)'
    r'|(?:note|notes|remark|remarks|disclaimer|statement|summary|source|split|study\s*id|baseline|reference|run\s*id)'
    r')\s*[:：]',
    re.I,
)
# CommonMark 0.31.2 §4.1–§4.7, §5.1–§5.2, §6.3/§6.5–§6.7 & GFM §4.10 grammar definitions.
_MD_FENCE_BACKTICK_OPEN_RE = re.compile(r'^[ ]{0,3}(`{3,})([^`]*)$')
_MD_FENCE_TILDE_OPEN_RE = re.compile(r'^[ ]{0,3}(~{3,})(.*)$')
_MD_HEADING_RE = re.compile(r'^[ ]{0,3}#{1,6}(?:[ \t]+|$)')
# CommonMark 0.31.2 §4.3 Setext heading underline: 0..3 leading spaces, 1+ '=' or 1+ '-', optional trailing spaces/tabs.
_MD_SETEXT_UNDERLINE_RE = re.compile(r'^[ ]{0,3}(?:=+|-+)[ \t]*$')
_MD_HR_RE = re.compile(r'^[ ]{0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$')
# CommonMark 0.31.2 §4.6 HTML blocks (Types 1–7) and §6.6/§6.7 inline raw HTML / autolinks.
_HTML_LINE_ATTR_RE_STR = (
    r'''(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*'''
    r'''(?:[ \t]*=[ \t]*(?:[^\s"'=<>`]+|'[^']*'|"[^"]*"))?)'''
)
_HTML_LINE_OPEN_TAG_RE_STR = rf'<[A-Za-z][A-Za-z0-9-]*{_HTML_LINE_ATTR_RE_STR}*[ \t]*/?>'
_HTML_LINE_CLOSE_TAG_RE_STR = r'</[A-Za-z][A-Za-z0-9-]*[ \t]*>'
_MD_HTML_TYPE1_START_RE = re.compile(r'^[ ]{0,3}<(?:pre|script|style|textarea)(?:[ \t>]|$)', re.I)
_MD_HTML_TYPE1_END_RE = re.compile(r'</(?:pre|script|style|textarea)>', re.I)
_MD_HTML_TYPE2_START_RE = re.compile(r'^[ ]{0,3}<!--')
_MD_HTML_TYPE2_END_RE = re.compile(r'-->')
_MD_HTML_TYPE3_START_RE = re.compile(r'^[ ]{0,3}<\?')
_MD_HTML_TYPE3_END_RE = re.compile(r'\?>')
_MD_HTML_TYPE4_START_RE = re.compile(r'^[ ]{0,3}<![A-Za-z]')
_MD_HTML_TYPE4_END_RE = re.compile(r'>')
_MD_HTML_TYPE5_START_RE = re.compile(r'^[ ]{0,3}<!\[CDATA\[')
_MD_HTML_TYPE5_END_RE = re.compile(r'\]\]>')
_MD_HTML_TYPE6_START_RE = re.compile(
    r'^[ ]{0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup'
    r'|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset'
    r'|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol'
    r'|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr'
    r'|track|ul)(?:[ \t]|/>|>|$)',
    re.I,
)
_MD_HTML_TYPE7_START_RE = re.compile(
    rf'^[ ]{{0,3}}(?:{_HTML_LINE_OPEN_TAG_RE_STR}|{_HTML_LINE_CLOSE_TAG_RE_STR})[ \t]*$'
)
_MD_HTML_TYPE7_EXCLUDED_OPEN_RE = re.compile(r'^[ ]{0,3}<(?:pre|script|style|textarea)(?:[ \t/>]|$)', re.I)
_INLINE_HTML_COMMENT_RE = re.compile(r'<!--(?:>|->|.*?-->)', re.S)
_INLINE_HTML_PI_RE = re.compile(r'<\?.*?\?>', re.S)
_INLINE_HTML_CDATA_RE = re.compile(r'<!\[CDATA\[.*?\]\]>', re.S)
_INLINE_HTML_DECL_RE = re.compile(r'<![A-Za-z][^>]*>')
_INLINE_HTML_SCRIPT_STYLE_RE = re.compile(
    r'<(script|style)(?:[ \t\r\n]+[^>]*)?>.*?</\1[ \t\r\n]*>',
    re.I | re.S,
)
_INLINE_HTML_ATTR_RE_STR = (
    r'''(?:[ \t\r\n]+[A-Za-z_:][A-Za-z0-9_.:-]*'''
    r'''(?:[ \t\r\n]*=[ \t\r\n]*(?:[^\s"'=<>`]+|'[^']*'|"[^"]*"))?)'''
)
_INLINE_HTML_OPEN_TAG_RE = re.compile(
    rf'<[A-Za-z][A-Za-z0-9-]*{_INLINE_HTML_ATTR_RE_STR}*[ \t\r\n]*/?>'
)
_INLINE_HTML_CLOSE_TAG_RE = re.compile(r'</[A-Za-z][A-Za-z0-9-]*[ \t\r\n]*>')
_INLINE_HTML_ENTITY_RE = re.compile(
    r'&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[a-zA-Z][a-zA-Z0-9]{1,31});'
)
_INLINE_AUTOLINK_RE = re.compile(
    r'<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*>'
    r"|<[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*>"
)
_HTML_TAG_STRIP_RE = re.compile(
    rf'{_INLINE_HTML_OPEN_TAG_RE.pattern}|{_INLINE_HTML_CLOSE_TAG_RE.pattern}|<!--|-->|<!\[CDATA\[|\]\]>|<\?|\?>',
    re.S,
)
_ASCII_PUNCT_CHARS = frozenset(r'!"#$%&\'()*+,-./:;<=>?@[\]^_`{|}~')
_MD_LIST_MARKER_RE = re.compile(r'^([-*+]|(\d{1,9})([.)、]))(?=[ \t]|$)')
_MD_TABLE_SEP_RE = re.compile(
    r'^[ ]{0,3}(?:\|[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?'
    r'|[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)+\|?)[ \t]*$'
)
_GFM_TABLE_DELIM_CELL_RE = re.compile(r'^[ \t]*:?-+:?[ \t]*$')
_NON_PUNCT_CHAR_RE = re.compile(r'[0-9A-Za-z\u4e00-\u9fff]')
# Explicit validation-set discourse antecedent required to reset prev_block_had_test after a test-set mention.
# Requires an explicit validation dataset/cohort/sample noun (never bare process noun "Validation was pending").
_VAL_ANTECEDENT_RE = re.compile(
    r'验证(?:集|分集|病例|队列|样本|患者|子集|子群|亚组|组|数据集?|错例)'
    r'|\b(?:validation|valid|val)[_ -]+(?:set|split|cohort|subset|dataset|group|cases?|samples?|patients?|subjects?|data|predictions?|preds?|errors?|failures?|results?)\b',
    re.I,
)
_VAL_NEG_LEFT_RE = re.compile(
    r'(?:'
    r'(?:未(?:曾|经)?|没有|没|尚未|暂未|还未|还没|并未|并不|不(?:得|可|会|再|应|准|予)?|绝不|决不|禁止|严禁|待)'
    r'(?:被|予|进行|开展|加以|予以)?'
    r'(?:考虑|纳入|使用|采用|用|基于|包含|涉及|选取|选择|评估|评测|分析|核对|查看|检查|复核|审阅|执行|运行|完成|依赖|参考|在|对|从)'
    r'|并非|绝非|而非|不是|不属于|不同于|非|排除|剔除|忽略|跳过|除了|除|无需|无须|无关'
    r'|\b(?:not|never|no|neither|non[- ]?|without(?:\s+(?:using|use\s+of|relying\s+on|including|considering|reviewing|inspecting|checking|evaluating|analy[sz]ing|examining|running|accessing|touching))?'
    r'|exclud(?:e[ds]?|ing)|omit(?:ted|ting|s)?|skip(?:ped|ping|s)?|ignor(?:e[ds]?|ing)|defer(?:red|ring|s)?|pending'
    r'|except(?:\s+for)?|other\s+than|rather\s+than|instead\s+of|outside(?:\s+of)?'
    r'|(?:not\s+yet|yet\s+to)\s+(?:use|consider|review|inspect|check|evaluate|analy[sz]e|run|include)'
    r'|(?:did|do|does|has|have|had)\s+not\s+(?:yet\s+)?(?:use|consider|include|check|review|inspect|evaluate|analy[sz]e|rely\s+on|run))'
    r'(?:\s+(?:on|from|in|for|of|the|any|our|this|that|internal|local|held[- ]?out|hold[- ]?out|holdout)){0,4}'
    r')\s*(?:任何|本|该|纯|正式|独立|内部|留出)?\s*$',
    re.I,
)
_VAL_NEG_RIGHT_RE = re.compile(
    r'(?:'
    r'(?:尚未|暂未|并未|还未|还没|未曾|未(?:被)?|没有(?:被)?|没(?:被)?|不予|不被|不得|不可|无法|难以)'
    r'(?:被|予|进行|开展|加以|予以)?(?:考虑|纳入|使用|采用|分析|检查|查看|复核|审阅|评估|评测|执行|运行|完成|开展|处理|触碰|接触|选取|选择|启用|参与|作为|就绪)'
    r'|待(?:考虑|纳入|使用|分析|检查|复核|评估|执行|运行|完成|开展|处理|审阅|定|补|测|跑|确认|就绪)'
    r'|暂缓|推迟|搁置|未就绪|尚未就绪|不可用|被排除|已排除|被剔除|已剔除|被忽略|被跳过'
    r'|\b(?:was|were|is|are|has\s+been|have\s+been|had\s+been|remains?|remained|stays?|stayed|kept|being)\s+'
    r'(?:still\s+|currently\s+|yet\s+)?(?:'
    r'not\s+(?:yet\s+)?(?:been\s+)?(?:used|considered|included|employed|applied|selected|checked|reviewed|inspected|evaluated|analy[sz]ed|examined|assessed|audited|processed|run|completed|finished|done|touched|accessed|available|ready|collected|prepared|finalized|verified|incorporated|leveraged|consulted)\b'
    r'|never\b|no\s+longer\b|excluded\b|omitted\b|skipped\b|ignored\b|pending\b|deferred\b|postponed\b|delayed\b'
    r'|unavailable\b|unreviewed\b|uninspected\b|unchecked\b|unexamined\b|unassessed\b|unevaluated\b|unprocessed\b'
    r'|unanaly[sz]ed\b|untouched\b|unused\b|unconsidered\b|unrun\b|incomplete\b|unfinished\b|tbd\b|todo\b'
    r')'
    r'|\b(?:has|have|had)\s+(?:not|never)\s+(?:yet\s+)?been\b'
    r"|\b(?:wasn'?t|weren'?t|isn'?t|aren'?t|hasn'?t|haven'?t|hadn'?t)\b"
    r'|\b(?:not\s+yet|yet\s+to\s+be|(?:to|will|shall|would)\s+be\s+(?:run|evaluated|reviewed|inspected|checked|analy[sz]ed|considered|used|completed|done|performed|conducted|examined|audited|processed))\b'
    r')',
    re.I,
)
_VAL_RIGHT_CLAUSE_BOUNDARY_RE = re.compile(
    r'\b(?:while|whereas|although|though|however)\b|而(?![非且是已])|然而|不过',
    re.I,
)
_APPOS_CLOSE_COMMA_NOT_CONJ_RE = re.compile(
    r'^\s*[,，]\s*(?!(?:while|whereas|and|but|or|although|though|however|yet|because|since|which|that|who|where|when)\b'
    r'|(?:而(?![非且是已])|但是|但|然而|不过|并且|而且|且|同时))',
    re.I,
)
_CLAUSE_FRONTED_SUBORD_RE = re.compile(r'^(?:while|whereas)\b\s+', re.I)
_CLAUSE_MID_SPLIT_RE = re.compile(
    r'(?:,\s*(?:while|whereas|and|but)\s+'
    r'|\s+(?:while|whereas)\s+'
    r'|[，,]?\s*而(?![非且是已])\s*'
    r'|[，,]\s*(?:而且|但是|但|且|并且|同时)\s*)',
    re.I,
)
_CLAUSE_RESTRICT_LEFT_EN_RE = re.compile(r'\b(?:only|just|merely|except|not)\s*$', re.I)
_CLAUSE_RESTRICT_LEFT_ZH_RE = re.compile(r'(?:仅|只|除|非)\s*$')
_CROSS_PARA_LEAD_RE = re.compile(
    r'^(?:但是|但|不过|然而|只是|而是|却|除了|除|另外|此外|同时|并且|而且|并|且|仅|只'
    r'|(?:but|however|yet|whereas|while|although|though|except|instead|rather\s+than|nevertheless|nonetheless'
    r'|also|additionally|furthermore|moreover|meanwhile|in\s+addition|only|just|merely)\b)',
    re.I,
)
_ZH_REF_QI = r'(?<![尤极与])其(?![他余中实次一二三间后前上下内外])'
_ZH_BACKREF_SAME_RE_STR = (
    r'(?:同一(?:个|批)?|上述|前述|前文)(?:的)?'
    r'(?:队列|集|测试集|分集|数据集|子集|数据|病例|样本|患者|预测(?:结果)?|结果)'
)
_EN_BACKREF_SAME_RE_STR = (
    r'\b(?:(?:the|this|that|these|those)\s+same\s+'
    r'(?:cohort|set|split|data|dataset|subgroup|subset|group|fold|cases?|patients?|samples?|subjects?|predictions?|preds?|outputs?)'
    r'|same\s+(?:cohort|set|split|dataset|fold)'
    r'|the\s+(?:aforementioned|above|previous|prior)\s+'
    r'(?:cohort|set|split|data|dataset|subgroup|subset|fold|cases?|patients?|samples?|subjects?)'
    r'|(?:this|that|these|those)\s+'
    r'(?:set|split|cohort|subset|subgroup|dataset|fold|group|data|cases?|patients?|samples?|subjects?|predictions?|preds?|outputs?|probabilities|probs?|logits?|labels?|results?))\b'
)
_PRONOUN_BACKREF_RE = re.compile(
    rf'(?:在其上|从中|{_ZH_REF_QI}|它(?:们)?'
    r'|该(?:集|测试集|分集|子集|数据|队列|预测(?:结果)?|结果|批|组|样本|病例|部分)'
    rf'|{_ZH_BACKREF_SAME_RE_STR}'
    r'|前者|后者|上述'
    r'|\b(?:its|them|their|theirs|those|these)\b'
    r'|\bit\b(?!\s+(?:is|was)\s+(?:not\s+)?(?:clear|evident|obvious|important|noted|notable|necessary|possible|expected|worth|recommended|likely|unlikely|true|false)\b)'
    rf'|{_EN_BACKREF_SAME_RE_STR})',
    re.I,
)
_BACKREF_PHRASE_RE = re.compile(
    rf'(?:在其上|从中|{_ZH_REF_QI}|它(?:们)?'
    r'|该(?:集|测试集|分集|子集|数据|队列|预测(?:结果)?|结果|批|组|样本|病例|部分)'
    rf'|{_ZH_BACKREF_SAME_RE_STR}|前者'
    r'|\b(?:its|them|their|theirs)\b'
    r'|\bit\b(?!\s+(?:is|was)\s+(?:not\s+)?(?:clear|evident|obvious|important|noted|notable|necessary|possible|expected|worth|recommended|likely|unlikely|true|false)\b)'
    rf'|{_EN_BACKREF_SAME_RE_STR})',
    re.I,
)
_LINE_PREFIX_STRIP_RE = re.compile(r'^\s*(?:#{1,6}\s+|(?:[-*+]|\d+[.)、])\s+)?')
_CROSS_PARA_USE_RE = re.compile(
    _SENTENCE_AFFIRMATIVE_USE_RE.pattern
    + r'|(?<![未不没无])(?<!没有)(?<!并未)(?<!并不)(?<!绝不)(?<!禁止)(?<!严禁)(?<!零)'
    r'(?:使用|采用|读取|查看|检查|抽取|挑选|统计|分析|评估|评测|计算|汇总|参考|利用|借助|基于'
    r'|推理|推断|前向推理|前向计算|前向|预测|运行|跑|测试|检视|审视|观察|复核|比较|对比|打分|评分|度量|测算|估计|估算|测得|量化|获取|生成)'
    + r'|(?<!\bnot\s)(?<!\bnever\s)(?<!\bwithout\s)(?<!\bno\s)\b(?:'
    r'(?:was|were|is|are|be|been)\s+(?:used|accessed|read|evaluated|checked|inspected|analy[sz]ed|included|mixed|sampled|reviewed|applied|tested|scored|inferred|predicted|compared|examined|observed|viewed)'
    r'|(?:ran|run(?:ning)?|perform(?:ed|ing)?|execut(?:e[ds]?|ing)|conduct(?:ed|ing)?)\s+(?:(?:the|our|a|this|each|all|candidate|baseline|proposed)\s+)?(?:model|network|checkpoint|detector|classifier|segmenter|pipeline|forward\s+pass|inference|predictions?|evaluation|testing|scoring|auditing|analysis|inspection)'
    r'|(?:fed|feed(?:ing)?|pass(?:ed|ing)?|forward(?:ed|ing)?)\s+(?:it|them)\b'
    r'|(?:obtain(?:ed|ing)?|generat(?:e[ds]?|ing)|produc(?:e[ds]?|ing)|collect(?:ed|ing)?)\s+(?:(?:the|its|their)\s+)?(?:predictions?|preds?|outputs?|probabilities|probs?|logits?|scores?|metrics?|results?|errors?|failures?)'
    r'|used|using|accessed|checked|inspected|evaluated|re-?evaluat(?:e[ds]?|ing)|analy[sz]ed|applied|reviewed|audited|examined|observ(?:e[ds]?|ing)|view(?:ed|ing)?|look(?:ed|ing)?\s+at'
    r'|infer(?:red|ring|ence)|predict(?:ed|ing)?|scor(?:e[ds]?|ing)|test(?:ed|ing)|compar(?:e[ds]?|ing)|rank(?:ed|ing)?'
    r'|estimat(?:e[ds]?|ing)|measur(?:e[ds]?|ing)|quantif(?:y|ied|ying)|comput(?:e[ds]?|ing)|calculat(?:e[ds]?|ing)|deriv(?:e[ds]?|ing)|extract(?:ed|ing)?|sampl(?:e[ds]?|ing)'
    r'|prob(?:e[ds]?|ing)|quer(?:y|ied|ying)|chos(?:e|en)|choos(?:e|ing)|maximi[sz](?:e[ds]?|ing)|optimi[sz](?:e[ds]?|ing))\b',
    re.I,
)
_INTERVENING_AFFIRMATIVE_VERB_RE = re.compile(
    r'使用|采用|基于|纳入|包含|涵盖|读取|读入|查看|检查|计算|统计|分析|评估|评测|融合|混合|混用|混入'
    r'|合并|加做|加入|加上|补充|附带|参考|依赖|抽取|挑选|汇总|收集|来源|来自|源于|取自|抽自|测得|跑了|运行'
    r'|用|看|仅|只'
    r'|\b(?:use[ds]?|using|based|deriv(?:e[ds]?|ing)|comput(?:e[ds]?|ing)|evaluat(?:e[ds]?|ing)'
    r'|analy[sz](?:e[ds]?|ing)|includ(?:e[ds]?|ing)|add(?:ed|ing)?|mix(?:ed|ing)?|combin(?:e[ds]?|ing)'
    r'|merg(?:e[ds]?|ing)|sampl(?:e[ds]?|ing)|extract(?:ed|ing)?|collect(?:ed|ing)?|inspect(?:ed|ing)?'
    r'|check(?:ed|ing)?|read(?:ing)?|view(?:ed|ing)?|look(?:ed|ing)?|refer(?:red|ring)?|rely(?:ing)?'
    r'|run(?:ning)?|ran|only)\b',
    re.I,
)
_LEFT_AFFIRMATIVE_OR_PREP_RE = re.compile(
    _INTERVENING_AFFIRMATIVE_VERB_RE.pattern
    + r'|在|从|对|把|将|数据源|分集|\b(?:with|from|on|via|by|in|of|into)\b',
    re.I,
)
_SOURCE_KEY_BEFORE_COLON_RE = re.compile(
    r'(?:数据来源|数据源|来源|分集|source|split)\s*[:：=]\s*$',
    re.I,
)
_NEGATED_PREP_LEFT_RE = re.compile(
    r'(?:未(?:曾|经)?|没有|没|不(?:得|可|会|再|应|准)?|并未|并不|绝不|决不|禁止|严禁)(?:对|在|从|将|把)(?:任何|本|该)?\s*$'
)
_NEGATED_PREP_RIGHT_ACTION_RE = re.compile(
    r'^(?:上|中|内|进行|做|开展|执行|实施|评估|评测|统计|分析|使用|用于|读取|读入|查看|检查|抽取|挑选|纳入|包含|触碰|接触|计算|推理|测试|运行|调参|选型|解剖|复核|采样)'
)
_PASSIVE_RIGHT_ZERO_TOUCH_RE = re.compile(
    r'^(?:[\s]*(?:全程|始终|完全|严格|绝对|均|都|仍|仍然|保持|一直|依然|处于|全部|一律'
    r'|is|are|was|were|be|been|remains?|remained|stays?|stayed|kept|strictly|completely|fully|always|still)?[\s]*){0,3}'
    r'(?:'
    r'零(?:触碰|接触|使用|涉及|泄漏|泄露)'
    r'|(?:未(?:曾|经)?|不(?:得|可|会|再|应|准)?|没有|没|并未|并不|绝不|决不|禁止|严禁|杜绝)'
    r'(?:被|遭)?(?:触碰|接触|碰|使用|用|纳入|包含|含|涵盖|读取|读入|涉及|混入|混用|动用|统计|分析|派生|评估|评测|查看|检查|抽取|挑选|参与|访问|参考|利用|开启|解封)'
    r'|保持隔离|严格隔离|完全隔离|已隔离|被排除|已排除|被屏蔽|被剔除'
    r'|\b(?:zero[- ]?touch|untouched|unused|unaccessed|excluded|isolated|strictly\s+isolated'
    r'|not\s+used|not\s+touched|never\s+used|never\s+touched|never\s+accessed|not\s+accessed'
    r'|not\s+read|not\s+evaluated|not\s+included|not\s+involved|not\s+inspected)\b'
    r')',
    re.I,
)
_PASSIVE_RIGHT_PAREN_ZERO_TOUCH_RE = re.compile(
    r'^\s*[\(（]\s*(?:'
    r'零触碰|未使用|未触碰|没有使用|没有触碰|已隔离|严格隔离|完全隔离'
    r'|zero[- ]?touch|untouched|unused|not\s+used|not\s+touched|excluded'
    r')\s*[\)）]',
    re.I,
)
_RUN_ID_TOKEN_RE = re.compile(r'(?<![A-Za-z0-9_-])r-[0-9a-f]{10}(?![A-Za-z0-9_-])')
_TEST_ID_TOKEN_RE = re.compile(r'(?<![A-Za-z0-9_-])t-[0-9a-f]{8}(?![A-Za-z0-9_-])')
_UNFINISHED_EVIDENCE_RE = re.compile(
    r'\b(?:tbd|todo|tbc|pending|placeholder|later|n/?a)\b'
    r'|will\s+(?:run|do|add|complete|verify|execute|conduct)'
    r'|to\s+be\s+(?:run|done|added|completed|verified|determined)'
    r'|after\s+freeze|post[- ]?freeze'
    r'|待补|待填|待测|待跑|待完成|冻结后|后续再|稍后补',
    re.I,
)


def _strip_md_inline(text: str) -> str:
    s = text.replace('**', '').replace('__', '').replace('~~', '').replace('`', '').replace('*', '')
    s = re.sub(r'(?<!\w)_|_(?!\w)', '', s)
    return re.sub(r'\s+', ' ', s).strip()


def _normalize_split_field_value(raw_val: str) -> str:
    """Normalize explicit data-split value for closed canonical whitelist lookup."""
    s = _SPLIT_QUOTE_CHARS_RE.sub('', _strip_md_inline(raw_val))
    s = (
        s.replace('（', '(')
        .replace('）', ')')
        .replace('，', ',')
        .replace('、', ',')
        .replace('；', ';')
    )
    s = re.sub(r'\s+', ' ', s).strip().lower()
    s = re.sub(r'(?<!\s)\(', ' (', s)
    s = re.sub(r'\(\s+', '(', s)
    s = re.sub(r'\s+\)', ')', s)
    s = re.sub(r'\s*,\s*', ', ', s)
    # Optionally strip standalone pure validation sample-count parentheticals like (n=50) / (50 例).
    s = _PURE_SAMPLE_COUNT_PAREN_RE.sub('', s)
    s = re.sub(r'\s+', ' ', s).strip()
    s = re.sub(r'\s*,\s*', ', ', s)
    return s


def _validate_split_field_closed_whitelist(raw_val: str, lineno: int) -> None:
    """Layer 1: Enforce closed finite canonical whitelist on explicit data-split fields."""
    norm = _normalize_split_field_value(raw_val)
    if not norm:
        raise GateError(
            f'val_error_autopsy.md 第 {lineno} 行数据分集声明为空，'
            '分集字段须填标准枚举值 `验证集` 或 `val`（严禁混合测试集）'
        )
    if norm not in _CANONICAL_SPLIT_WHITELIST:
        raise GateError(
            f'val_error_autopsy.md 第 {lineno} 行数据分集声明不在纯验证集封闭标准枚举内（收到: "{raw_val}"）；'
            '分集字段须填标准枚举值 `验证集` 或 `val`（可选标准零触碰短语如 `验证集（零触碰锁定测试集）`），'
            '严禁混合测试集或填写自由长句'
        )


def _find_sentence_contrast(sent: str) -> str | None:
    m = _SENTENCE_CONTRAST_CONJ_RE.search(sent)
    if m is not None:
        return m.group(0)
    for zm in _ZH_RESTRICTIVE_CHAR_RE.finditer(sent):
        if _ZH_RESTRICTIVE_VAL_OK_RE.match(sent[zm.end():]) is None:
            return sent[zm.start():min(len(sent), zm.end() + 8)].strip()
    for om in re.finditer(r'\bonly\b', sent, re.I):
        if (
            _EN_ONLY_PRE_VAL_OK_RE.search(sent[:om.start()]) is None
            and _EN_ONLY_POST_VAL_OK_RE.match(sent[om.end():]) is None
        ):
            return sent[om.start():min(len(sent), om.end() + 16)].strip()
    return None


def _find_reversed_exclusion(text: str) -> str | None:
    """Syntactically detect reversed exclusion (negation/failure before exclusion verb in the same clause).

    Allows arbitrary intervening adverbial modifiers (e.g. "没有成功排除", "未能彻底有效隔离",
    "failed to properly exclude", "was not cleanly removed"), while avoiding false positives
    when an independent negated zero-touch VP + coordinator precedes the exclusion verb
    (e.g. "未使用且已排除", "was not used and strictly excluded").
    """
    for clause in _CLAUSE_SPLIT_RE.split(text):
        c = clause.strip()
        if not c:
            continue
        pm = _ZH_POST_EXCLUSION_FAIL_RE.search(c)
        if pm is not None:
            return pm.group(0)
        for ex in _ZH_EXCLUSION_VERB_RE.finditer(c):
            left = c[:ex.start()]
            for neg in reversed(list(_ZH_NEG_OR_FAIL_TRIGGER_RE.finditer(left))):
                between = left[neg.end():]
                if len(between) > 36:
                    break
                if _ZH_INDEP_ZERO_TOUCH_VP_COORD_RE.search(between):
                    continue
                if _ZH_INDEP_ZERO_TOUCH_VP_DONE_RE.search(between):
                    continue
                return c[neg.start():ex.end()].strip()
        for ex in _EN_EXCLUSION_VERB_RE.finditer(c):
            left = c[:ex.start()]
            for neg in reversed(list(_EN_NEG_OR_FAIL_TRIGGER_RE.finditer(left))):
                between = left[neg.end():]
                if len(between) > 48:
                    break
                if _EN_INDEP_ZERO_TOUCH_VP_COORD_RE.search(between):
                    continue
                if _EN_SUBORD_BOUNDARY_RE.search(between):
                    continue
                return c[neg.start():ex.end()].strip()
    return None


def _is_blank_line(line: str) -> bool:
    """CommonMark 0.31.2 §2.1 blank line: ONLY ASCII space (U+0020) and tab (U+0009)."""
    return line.strip(' \t\r\n') == ''


def _normalize_link_label(label: str) -> str:
    """CommonMark 0.31.2 §4.7 link label normalization (strip ASCII ws, collapse runs, Unicode casefold)."""
    return re.sub(r'[ \t\r\n]+', ' ', label.strip(' \t\r\n')).casefold()


def _leading_indent_cols(line: str) -> tuple[int, int]:
    """Return (indent_columns, first_non_ws_index) using CommonMark §2.2 4-column tab stops."""
    cols = 0
    idx = 0
    n = len(line)
    while idx < n:
        ch = line[idx]
        if ch == ' ':
            cols += 1
            idx += 1
        elif ch == '\t':
            cols += 4 - (cols % 4)
            idx += 1
        else:
            break
    return cols, idx


def _strip_indent_cols(line: str, n_cols: int) -> str:
    """Strip up to n_cols leading whitespace columns, expanding partial tabs to spaces."""
    cols = 0
    idx = 0
    n = len(line)
    while idx < n and cols < n_cols:
        ch = line[idx]
        if ch == ' ':
            cols += 1
            idx += 1
        elif ch == '\t':
            next_cols = cols + (4 - (cols % 4))
            idx += 1
            if next_cols > n_cols:
                return (' ' * (next_cols - n_cols)) + line[idx:]
            cols = next_cols
        else:
            break
    return line[idx:]


def _match_fence_open(raw_line: str) -> tuple[str, int, str] | None:
    """Match CommonMark 0.31.2 §4.5 fenced code block opening (0..3 spaces, >=3 ` or ~).

    Returns (fence_char, fence_len, info_string) or None.
    """
    m_bt = _MD_FENCE_BACKTICK_OPEN_RE.match(raw_line)
    if m_bt is not None:
        return ('`', len(m_bt.group(1)), m_bt.group(2).strip(' \t'))
    m_td = _MD_FENCE_TILDE_OPEN_RE.match(raw_line)
    if m_td is not None:
        return ('~', len(m_td.group(1)), m_td.group(2).strip(' \t'))
    return None


def _is_fence_close(raw_line: str, fence_char: str, fence_len: int) -> bool:
    """Match CommonMark 0.31.2 §4.5 closing fence: 0..3 spaces, >=fence_len same char, optional ws only."""
    cols, idx = _leading_indent_cols(raw_line)
    if cols > 3:
        return False
    n = len(raw_line)
    j = idx
    while j < n and raw_line[j] == fence_char:
        j += 1
    if j - idx < fence_len:
        return False
    return raw_line[j:].strip(' \t') == ''


def _match_html_block_start(raw_line: str, *, can_start_type7: bool) -> tuple[str, object] | None:
    """Match CommonMark 0.31.2 §4.6 HTML block start conditions (Types 1–7).

    Types 1–5 end on the first line matching their explicit closing delimiter (including the
    opening line itself). Types 6–7 ALWAYS persist until the first blank line or EOF
    (never terminating early on closing tags, self-closing tags, or void elements).
    """
    if _MD_HTML_TYPE1_START_RE.match(raw_line):
        return ('end_re', _MD_HTML_TYPE1_END_RE)
    if _MD_HTML_TYPE2_START_RE.match(raw_line):
        return ('end_re', _MD_HTML_TYPE2_END_RE)
    if _MD_HTML_TYPE3_START_RE.match(raw_line):
        return ('end_re', _MD_HTML_TYPE3_END_RE)
    if _MD_HTML_TYPE4_START_RE.match(raw_line):
        return ('end_re', _MD_HTML_TYPE4_END_RE)
    if _MD_HTML_TYPE5_START_RE.match(raw_line):
        return ('end_re', _MD_HTML_TYPE5_END_RE)
    if _MD_HTML_TYPE6_START_RE.match(raw_line):
        return ('until_blank', None)
    if (
        can_start_type7
        and not _MD_HTML_TYPE7_EXCLUDED_OPEN_RE.match(raw_line)
        and _MD_HTML_TYPE7_START_RE.match(raw_line)
    ):
        return ('until_blank', None)
    return None


def _split_gfm_table_cells(line: str) -> list[str]:
    """Split a GFM §4.10 table row into cells respecting backslash-escaped pipes."""
    s = line.strip(' \t')
    if s.startswith('|'):
        s = s[1:]
    # Strip trailing unescaped pipe if present.
    if s.endswith('|'):
        bs = 0
        k = len(s) - 2
        while k >= 0 and s[k] == '\\':
            bs += 1
            k -= 1
        if bs % 2 == 0:
            s = s[:-1]
    cells: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == '\\' and i + 1 < n and s[i + 1] == '|':
            buf.append('|')
            i += 2
            continue
        if ch == '|':
            cells.append(''.join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append(''.join(buf))
    return cells


def _is_gfm_table_delim_row(line: str) -> list[str] | None:
    """Return delimiter cells if line is a valid GFM §4.10 table delimiter row."""
    cols, _ = _leading_indent_cols(line)
    if cols > 3:
        return None
    stripped = line.strip(' \t')
    if not stripped or ('|' not in stripped and ':' not in stripped):
        return None
    cells = _split_gfm_table_cells(line)
    if not cells:
        return None
    for cell in cells:
        if not _GFM_TABLE_DELIM_CELL_RE.match(cell):
            return None
    return cells


def _is_gfm_table_start(lines: list[str], idx: int) -> bool:
    """Check whether lines[idx] and lines[idx+1] form a valid GFM §4.10 table header+delimiter."""
    if idx + 1 >= len(lines):
        return False
    header = lines[idx]
    delim = lines[idx + 1]
    h_cols, _ = _leading_indent_cols(header)
    if h_cols > 3 or _is_blank_line(header):
        return False
    d_cells = _is_gfm_table_delim_row(delim)
    if d_cells is None:
        return False
    if len(d_cells) > 1 and '|' not in header:
        return False
    h_cells = _split_gfm_table_cells(header)
    return len(h_cells) == len(d_cells)


def _is_md_table_line(raw_line: str) -> bool:
    s = raw_line.strip(' \t')
    if not s or '|' not in s:
        return False
    if s.startswith('|'):
        return True
    if _MD_TABLE_SEP_RE.match(raw_line):
        return True
    return s.count('|') >= 2


def _try_parse_link_ref_def(lines: list[str], start_idx: int) -> tuple[int, str] | None:
    """Parse CommonMark 0.31.2 §4.7 link reference definition starting at start_idx.

    Returns (exclusive_end_line_index, normalized_label) if matched, else None.
    Handles multi-line labels, destinations, and quoted/parenthesized titles
    (including CommonMark Examples 200–201 fallback).
    """
    cols, pos0 = _leading_indent_cols(lines[start_idx])
    if cols > 3 or pos0 >= len(lines[start_idx]) or lines[start_idx][pos0] != '[':
        return None

    max_end = min(len(lines), start_idx + 32)
    chunk_end = start_idx
    while chunk_end < max_end and not _is_blank_line(lines[chunk_end]):
        chunk_end += 1
    if chunk_end == start_idx:
        return None
    chunk = '\n'.join(lines[start_idx:chunk_end])
    n = len(chunk)

    # 1. Link label: '[' + 1..999 chars with >=1 non-ws, no unescaped '[' or ']' + ']:'
    pos = pos0 + 1
    label_start = pos
    label_chars = 0
    has_non_ws = False
    while pos < n:
        ch = chunk[pos]
        if ch == '\\' and pos + 1 < n and chunk[pos + 1] != '\n':
            has_non_ws = True
            label_chars += 2
            pos += 2
            if label_chars > 999:
                return None
            continue
        if ch == '[':
            return None
        if ch == ']':
            break
        if ch not in (' ', '\t', '\n'):
            has_non_ws = True
        label_chars += 1
        if label_chars > 999:
            return None
        pos += 1
    if pos >= n or chunk[pos] != ']' or not has_non_ws:
        return None
    raw_label = chunk[label_start:pos]
    pos += 1
    if pos >= n or chunk[pos] != ':':
        return None
    pos += 1

    # 2. Optional whitespace + up to one newline before destination.
    while pos < n and chunk[pos] in (' ', '\t'):
        pos += 1
    if pos < n and chunk[pos] == '\n':
        pos += 1
        while pos < n and chunk[pos] in (' ', '\t'):
            pos += 1
    if pos >= n:
        return None

    # 3. Link destination: <...> or bare balanced-paren non-ws token.
    if chunk[pos] == '<':
        pos += 1
        while pos < n:
            ch = chunk[pos]
            if ch == '\\' and pos + 1 < n and chunk[pos + 1] != '\n':
                pos += 2
                continue
            if ch in ('<', '\n'):
                return None
            if ch == '>':
                pos += 1
                break
            pos += 1
        else:
            return None
    else:
        dest_start = pos
        paren_depth = 0
        while pos < n:
            ch = chunk[pos]
            if ch in (' ', '\t', '\n') or ord(ch) < 0x20 or ord(ch) == 0x7F:
                break
            if ch == '\\' and pos + 1 < n and chunk[pos + 1] in _ASCII_PUNCT_CHARS:
                pos += 2
                continue
            if ch == '(':
                paren_depth += 1
                if paren_depth > 32:
                    return None
                pos += 1
                continue
            if ch == ')':
                if paren_depth == 0:
                    return None
                paren_depth -= 1
                pos += 1
                continue
            pos += 1
        if pos == dest_start or paren_depth != 0:
            return None

    # Check whether destination ends cleanly at EOL (only trailing ASCII spaces/tabs).
    after_dest = pos
    eol_scan = after_dest
    while eol_scan < n and chunk[eol_scan] in (' ', '\t'):
        eol_scan += 1
    dest_clean_eol = (eol_scan == n or chunk[eol_scan] == '\n')
    dest_line_offset = chunk[:after_dest].count('\n')
    valid_end_offset: int | None = (dest_line_offset + 1) if dest_clean_eol else None

    # 4. Optional title separated by [ \t]+ or [ \t]*\n[ \t]*.
    sep_start = after_dest
    sep_pos = sep_start
    while sep_pos < n and chunk[sep_pos] in (' ', '\t'):
        sep_pos += 1
    title_on_new_line = False
    if sep_pos < n and chunk[sep_pos] == '\n':
        title_on_new_line = True
        sep_pos += 1
        while sep_pos < n and chunk[sep_pos] in (' ', '\t'):
            sep_pos += 1
    has_sep = sep_pos > sep_start

    if has_sep and sep_pos < n and chunk[sep_pos] in ('"', "'", '('):
        open_q = chunk[sep_pos]
        close_q = ')' if open_q == '(' else open_q
        tpos = sep_pos + 1
        title_ok = False
        while tpos < n:
            ch = chunk[tpos]
            if ch == '\\' and tpos + 1 < n and chunk[tpos + 1] != '\n':
                tpos += 2
                continue
            if open_q == '(' and ch == '(':
                break
            if ch == close_q:
                tpos += 1
                title_ok = True
                break
            tpos += 1
        if title_ok:
            tail = tpos
            while tail < n and chunk[tail] in (' ', '\t'):
                tail += 1
            if tail == n or chunk[tail] == '\n':
                valid_end_offset = chunk[:tpos].count('\n') + 1
            elif not title_on_new_line:
                return None
        elif not title_on_new_line:
            return None
    elif not dest_clean_eol:
        return None

    if valid_end_offset is None:
        return None
    return (start_idx + valid_end_offset, _normalize_link_label(raw_label))


def _match_blockquote_line(raw_line: str) -> str | None:
    """Strip one CommonMark 0.31.2 §5.1 blockquote marker (0..3 spaces + '>' + optional 1 col ws)."""
    cols, idx = _leading_indent_cols(raw_line)
    if cols > 3 or idx >= len(raw_line) or raw_line[idx] != '>':
        return None
    after = idx + 1
    if after >= len(raw_line):
        return ''
    ch = raw_line[after]
    if ch == ' ':
        return raw_line[after + 1:]
    if ch == '\t':
        # '>' occupies column (cols + 1); tab advances to next multiple of 4, consume 1 col as optional space.
        col_after_gt = cols + 1
        tab_width = 4 - (col_after_gt % 4)
        rem_spaces = max(0, tab_width - 1)
        return (' ' * rem_spaces) + raw_line[after + 1:]
    return raw_line[after:]


def _match_list_marker(raw_line: str, *, interrupting_para: bool) -> tuple[str, int, str] | None:
    """Match CommonMark 0.31.2 §5.2 list item marker (0..3 spaces + bullet/ordered marker).

    Returns (marker_text, content_indent_cols, first_inner_line) or None.
    When >=5 whitespace columns follow the marker (1 separator + >=4 indent), preserves >=4 leading
    spaces in first_inner_line per §5.2 Rule 2 so inner parsing classifies it as an indented code block.
    """
    cols, idx = _leading_indent_cols(raw_line)
    if cols > 3:
        return None
    m = _MD_LIST_MARKER_RE.match(raw_line[idx:])
    if m is None:
        return None
    marker = m.group(1)
    ordered_num = m.group(2)
    after_marker = idx + len(marker)
    cur_col = cols + len(marker)
    # Measure whitespace columns immediately after marker.
    j = after_marker
    ws_cols = 0
    n = len(raw_line)
    while j < n:
        ch = raw_line[j]
        if ch == ' ':
            ws_cols += 1
            cur_col += 1
            j += 1
        elif ch == '\t':
            step = 4 - (cur_col % 4)
            ws_cols += step
            cur_col += step
            j += 1
        else:
            break
    rest = raw_line[j:]
    is_empty = (rest == '')
    if interrupting_para:
        if is_empty:
            return None
        if ordered_num is not None and ordered_num != '1':
            return None
    if is_empty:
        return (marker, cols + len(marker) + 1, '')
    if ws_cols >= 5:
        return (marker, cols + len(marker) + 1, (' ' * (ws_cols - 1)) + rest)
    return (marker, cols + len(marker) + ws_cols, rest)


def _is_block_interrupt_line(lines: list[str], idx: int, *, in_quote: bool) -> bool:
    """Return True if lines[idx] starts a CommonMark/GFM block construct that interrupts a paragraph/table/lazy cont.

    Strictly uses CommonMark §2.1 ASCII-only blank lines and NEVER treats metadata/split lines
    (like `数据分集：val`) as block-interrupting constructs inside an active GFM table or quote.
    """
    raw_line = lines[idx]
    if _is_blank_line(raw_line):
        return True
    if _match_fence_open(raw_line) is not None:
        return True
    if _match_html_block_start(raw_line, can_start_type7=False) is not None:
        return True
    if _MD_HR_RE.match(raw_line):
        return True
    if _MD_HEADING_RE.match(raw_line):
        return True
    if _match_blockquote_line(raw_line) is not None:
        return True
    if _is_gfm_table_start(lines, idx):
        return True
    if _match_list_marker(raw_line, interrupting_para=True) is not None:
        return True
    return False


def _has_unclosed_inline_code_or_comment(raw_text: str) -> bool:
    """Return True if raw_text currently ends inside an unclosed inline backtick span or HTML comment."""
    n = len(raw_text)
    i = 0
    while i < n:
        ch = raw_text[i]
        if ch == '\\' and i + 1 < n and raw_text[i + 1] in _ASCII_PUNCT_CHARS:
            i += 2
            continue
        if ch == '`':
            j = i
            while j < n and raw_text[j] == '`':
                j += 1
            tick_len = j - i
            k = j
            matched_end = -1
            while k < n:
                if raw_text[k] == '`':
                    m = k
                    while m < n and raw_text[m] == '`':
                        m += 1
                    if m - k == tick_len:
                        matched_end = m
                        break
                    k = m
                else:
                    k += 1
            if matched_end != -1:
                i = matched_end
                continue
            return True
        if ch == '<' and raw_text.startswith('<!--', i):
            cm = _INLINE_HTML_COMMENT_RE.match(raw_text, i)
            if cm is not None:
                i = cm.end()
                continue
            return True
        i += 1
    return False


def _consume_gfm_table(lines: list[str], idx: int, *, in_quote: bool) -> int:
    """Consume a GFM §4.10 table (header, delimiter, and all contiguous body rows)."""
    end = idx + 2
    n = len(lines)
    while end < n:
        if _is_block_interrupt_line(lines, end, in_quote=in_quote):
            break
        end += 1
    return end


def _make_block(lineno: int, kind: str, clean: str, raw_line: str, *, is_split_field: bool = False) -> dict:
    return {
        'lineno': lineno,
        'kind': kind,
        'text': clean,
        'raw_text': raw_line,
        'raw_lines': [raw_line],
        'is_split_field': is_split_field,
        'line_count': 1,
    }


def _append_block_line(cur: dict, clean: str, raw_line: str) -> None:
    if clean:
        cur['text'] = f"{cur['text']} {clean}" if cur['text'] else clean
    cur['raw_text'] = f"{cur['raw_text']}\n{raw_line}" if cur['raw_text'] else raw_line
    cur['raw_lines'].append(raw_line)
    cur['line_count'] = cur.get('line_count', 1) + 1


def _parse_blocks_recursive(
    lines: list[str],
    base_lineno: int,
    *,
    in_quote: bool = False,
    in_list_item: bool = False,
    depth: int = 0,
) -> tuple[list[tuple[int, str]], list[dict], bool]:
    """Recursively parse CommonMark 0.31.2 §4–§5 + GFM §4.10 blocks.

    Uses CommonMark §2.1 ASCII-only blank lines so non-ASCII whitespace (e.g. U+00A0, U+3000)
    never terminates HTML blocks, tables, or lazy blockquotes.
    Returns (split_fields, blocks, ended_in_open_paragraph).
    """
    split_fields: list[tuple[int, str]] = []
    blocks: list[dict] = []
    cur: dict | None = None
    fence_state: tuple[str, int] | None = None  # (char, length)
    html_state: tuple[str, object] | None = None  # ('end_re', compiled_re) | ('until_blank', None)
    in_indented_code = False
    last_ended_open_para = False

    def _flush() -> None:
        nonlocal cur
        if cur is not None and (cur['text'].strip() or not _is_blank_line(cur['raw_text'])):
            blocks.append(cur)
        cur = None

    idx = 0
    n = len(lines)
    while idx < n:
        raw_line = lines[idx]
        lineno = base_lineno + idx
        is_blank = _is_blank_line(raw_line)
        raw_stripped_ascii = raw_line.strip(' \t\r\n')

        # 1. Active §4.5 fenced code block (same char, length >= opening len, optional ASCII ws only).
        if fence_state is not None:
            f_char, f_len = fence_state
            if _is_fence_close(raw_line, f_char, f_len):
                _flush()
                fence_state = None
                last_ended_open_para = False
                idx += 1
                continue
            if is_blank:
                if cur is not None and cur['kind'] == 'code':
                    cur['raw_text'] = f"{cur['raw_text']}\n"
                    cur['raw_lines'].append(raw_line)
                idx += 1
                continue
            clean = _strip_md_inline(raw_line)
            if cur is not None and cur['kind'] == 'code':
                _append_block_line(cur, clean, raw_line)
            else:
                _flush()
                cur = _make_block(lineno, 'code', clean, raw_line)
            last_ended_open_para = False
            idx += 1
            continue

        # 2. Active §4.6 HTML block (Types 1–5 until end_re across blanks; Types 6–7 until first ASCII blank/EOF).
        if html_state is not None:
            mode, spec = html_state
            if mode == 'until_blank':
                if is_blank:
                    html_state = None
                    _flush()
                    last_ended_open_para = False
                    idx += 1
                    continue
                clean = _strip_md_inline(raw_line)
                if cur is not None and cur['kind'] == 'html':
                    _append_block_line(cur, clean, raw_line)
                else:
                    cur = _make_block(lineno, 'html', clean, raw_line)
                last_ended_open_para = False
                idx += 1
                continue
            # Types 1–5 span blank lines until explicit closing delimiter.
            clean = _strip_md_inline(raw_line)
            if cur is not None and cur['kind'] == 'html':
                _append_block_line(cur, clean, raw_line)
            elif clean or not is_blank:
                cur = _make_block(lineno, 'html', clean, raw_line)
            if spec.search(raw_line) is not None:
                html_state = None
                _flush()
            last_ended_open_para = False
            idx += 1
            continue

        # 3. Active §4.4 indented code block (continues across internal ASCII blank lines until <4 cols non-blank).
        if in_indented_code:
            if is_blank:
                if cur is not None and cur['kind'] == 'code':
                    cur['raw_text'] = f"{cur['raw_text']}\n"
                    cur['raw_lines'].append(raw_line)
                idx += 1
                continue
            ic_cols, _ = _leading_indent_cols(raw_line)
            if ic_cols >= 4:
                clean = _strip_md_inline(raw_line)
                if cur is not None and cur['kind'] == 'code':
                    _append_block_line(cur, clean, raw_line)
                else:
                    cur = _make_block(lineno, 'code', clean, raw_line)
                last_ended_open_para = False
                idx += 1
                continue
            in_indented_code = False
            _flush()
            # Fall through to parse this <4-col line with cur is None.

        # 4. Strict CommonMark §2.1 ASCII blank line terminates open block.
        if is_blank:
            _flush()
            last_ended_open_para = False
            idx += 1
            continue

        indent_cols, _ = _leading_indent_cols(raw_line)

        # 5. §4.4 Indented code block start (>=4 cols, cannot interrupt an open paragraph/meta).
        if cur is None and indent_cols >= 4:
            in_indented_code = True
            clean = _strip_md_inline(raw_line)
            cur = _make_block(lineno, 'code', clean, raw_line)
            last_ended_open_para = False
            idx += 1
            continue

        # 6. §4.5 Fenced code block start (interrupts paragraphs; preserve info string for Fail-Closed audit).
        fence_open = _match_fence_open(raw_line)
        if fence_open is not None:
            _flush()
            f_char, f_len, f_info = fence_open
            fence_state = (f_char, f_len)
            if f_info:
                cur = _make_block(lineno, 'code', _strip_md_inline(f_info), f_info)
            last_ended_open_para = False
            idx += 1
            continue

        # 7. §4.6 HTML block start (Types 1–6 interrupt paragraphs; Type 7 only when cur is None).
        html_start = _match_html_block_start(raw_line, can_start_type7=(cur is None))
        if html_start is not None:
            _flush()
            mode, spec = html_start
            clean = _strip_md_inline(raw_line)
            cur = _make_block(lineno, 'html', clean, raw_line)
            if mode == 'end_re':
                if spec.search(raw_line) is not None:
                    _flush()
                else:
                    html_state = ('end_re', spec)
            else:
                # Types 6–7 ALWAYS remain in 'html' state until the first ASCII blank line or EOF.
                html_state = ('until_blank', None)
            last_ended_open_para = False
            idx += 1
            continue

        # 8. §4.3 Setext heading underline (converts ENTIRE preceding 1+ line paragraph/meta to heading).
        if cur is not None and cur['kind'] in ('paragraph', 'meta') and _MD_SETEXT_UNDERLINE_RE.match(raw_line):
            cur['kind'] = 'heading'
            _flush()
            last_ended_open_para = False
            idx += 1
            continue

        # 9. §4.1 Thematic break (HR; interrupts paragraphs).
        if _MD_HR_RE.match(raw_line):
            _flush()
            last_ended_open_para = False
            idx += 1
            continue

        # 10. §4.2 ATX heading (interrupts paragraphs).
        if _MD_HEADING_RE.match(raw_line):
            _flush()
            clean = _strip_md_inline(raw_line)
            if clean:
                blocks.append(_make_block(lineno, 'heading', clean, raw_line))
            last_ended_open_para = False
            idx += 1
            continue

        # 11. §5.1 Blockquote container (recursively parsed; collects valid lazy continuation lines).
        bq_first = _match_blockquote_line(raw_line)
        if bq_first is not None:
            _flush()
            bq_lines = [bq_first]
            j = idx + 1
            while j < n:
                nxt_bq = _match_blockquote_line(lines[j])
                if nxt_bq is not None:
                    bq_lines.append(nxt_bq)
                    j += 1
                    continue
                if _is_block_interrupt_line(lines, j, in_quote=True):
                    break
                # CommonMark §5.1 lazy continuation allowed only when inner blockquote ends in open paragraph.
                if depth < 24:
                    _, _, inner_open = _parse_blocks_recursive(
                        bq_lines, lineno, in_quote=True, depth=depth + 1,
                    )
                else:
                    inner_open = False
                if not inner_open:
                    break
                bq_lines.append(lines[j])
                j += 1
            if depth < 24:
                _bq_sf, bq_blocks, bq_open = _parse_blocks_recursive(
                    bq_lines, lineno, in_quote=True, depth=depth + 1,
                )
            else:
                bq_blocks = [
                    _make_block(lineno, 'quote', _strip_md_inline(' '.join(bq_lines)), '\n'.join(bq_lines))
                ]
                bq_open = False
            for b in bq_blocks:
                if b['kind'] in ('paragraph', 'list', 'meta'):
                    b['kind'] = 'quote'
                blocks.append(b)
            last_ended_open_para = bq_open
            idx = j
            continue

        # 12. §4.7 Link reference definition (cannot interrupt an open paragraph; stores normalized ref_label).
        if cur is None and indent_cols <= 3 and raw_stripped_ascii.startswith('['):
            ref_parsed = _try_parse_link_ref_def(lines, idx)
            if ref_parsed is not None:
                ref_end, norm_label = ref_parsed
                ref_raw_lines = lines[idx:ref_end]
                ref_clean = ' '.join(c for ln in ref_raw_lines if (c := _strip_md_inline(ln)))
                blk = {
                    'lineno': lineno,
                    'kind': 'link_ref',
                    'ref_label': norm_label,
                    'text': ref_clean or ' '.join(ln.strip(' \t') for ln in ref_raw_lines),
                    'raw_text': '\n'.join(ref_raw_lines),
                    'raw_lines': list(ref_raw_lines),
                    'is_split_field': False,
                    'line_count': len(ref_raw_lines),
                }
                blocks.append(blk)
                last_ended_open_para = False
                idx = ref_end
                continue

        # 13. GFM §4.10 Table (header + delimiter + contiguous body rows through ASCII blank / block interrupt).
        if _is_gfm_table_start(lines, idx):
            _flush()
            tbl_end = _consume_gfm_table(lines, idx, in_quote=in_quote)
            tbl_raw_lines = lines[idx:tbl_end]
            tbl_clean = ' '.join(c for ln in tbl_raw_lines if (c := _strip_md_inline(ln)))
            blocks.append({
                'lineno': lineno,
                'kind': 'table',
                'text': tbl_clean,
                'raw_text': '\n'.join(tbl_raw_lines),
                'raw_lines': list(tbl_raw_lines),
                'is_split_field': False,
                'line_count': len(tbl_raw_lines),
            })
            last_ended_open_para = False
            idx = tbl_end
            continue

        if _MD_TABLE_SEP_RE.match(raw_line):
            _flush()
            blocks.append(_make_block(lineno, 'structural', raw_stripped_ascii, raw_line))
            last_ended_open_para = False
            idx += 1
            continue

        clean = _strip_md_inline(raw_line)

        # 14. Layer-1 explicit split field (outside blockquotes, code, HTML, tables, link_ref).
        if not in_quote and clean:
            split_m = _SPLIT_FIELD_LINE_RE.match(clean)
            if split_m is not None:
                _flush()
                split_fields.append((lineno, split_m.group(1).strip()))
                blocks.append(_make_block(lineno, 'split_field', clean, raw_line, is_split_field=True))
                last_ended_open_para = False
                idx += 1
                continue

        # 15. Standalone pipe table line fallback.
        if _is_md_table_line(raw_line):
            _flush()
            if clean:
                blocks.append(_make_block(lineno, 'table', clean, raw_line))
            last_ended_open_para = False
            idx += 1
            continue

        # 16. §5.2 List item container (recursively parses inner content so nested quotes/HTML/code/headings
        #     retain their true non-prose block kind and NEVER reset prev_block_had_test).
        list_m = _match_list_marker(raw_line, interrupting_para=(cur is not None))
        if list_m is not None:
            _flush()
            marker, content_indent, first_inner = list_m
            li_lines = [first_inner]
            first_was_empty = (first_inner == '')
            j = idx + 1
            while j < n:
                nxt = lines[j]
                if _is_blank_line(nxt):
                    # CommonMark §5.2 Example 278: empty first-line list item cannot span an ASCII blank line.
                    if first_was_empty and len(li_lines) == 1:
                        break
                    # Keep blank line(s) inside list item ONLY if next non-blank line is indented >= content_indent.
                    k = j
                    while k < n and _is_blank_line(lines[k]):
                        k += 1
                    if k >= n:
                        break
                    k_cols, _ = _leading_indent_cols(lines[k])
                    if k_cols < content_indent:
                        break
                    while j < k:
                        li_lines.append('')
                        j += 1
                    continue
                nxt_cols, _ = _leading_indent_cols(nxt)
                if nxt_cols >= content_indent:
                    li_lines.append(_strip_indent_cols(nxt, content_indent))
                    j += 1
                    continue
                if _is_block_interrupt_line(lines, j, in_quote=in_quote):
                    break
                # Lazy continuation of open inner paragraph/quote inside list item.
                if depth < 24:
                    _, _, inner_open = _parse_blocks_recursive(
                        li_lines, lineno, in_quote=in_quote, in_list_item=True, depth=depth + 1,
                    )
                else:
                    inner_open = False
                if not inner_open:
                    break
                li_lines.append(nxt)
                j += 1

            if depth < 24:
                li_sf, li_blocks, li_open = _parse_blocks_recursive(
                    li_lines, lineno, in_quote=in_quote, in_list_item=True, depth=depth + 1,
                )
            else:
                li_sf = []
                li_blocks = [
                    _make_block(lineno, 'structural', _strip_md_inline(' '.join(li_lines)), '\n'.join(li_lines))
                ]
                li_open = False
            split_fields.extend(li_sf)
            for b_idx, b in enumerate(li_blocks):
                if in_quote:
                    if b['kind'] in ('paragraph', 'list', 'meta'):
                        b['kind'] = 'quote'
                elif b['kind'] in ('paragraph', 'meta'):
                    b['kind'] = 'list'
                    if b_idx == 0 and not in_list_item and b['text'] and not b['text'].startswith(f'{marker} '):
                        b['text'] = f"{marker} {b['text']}"
                blocks.append(b)
            last_ended_open_para = li_open
            idx = j
            continue

        # 17. Standalone pure-punctuation divider lines ONLY when cur is None (never split an open paragraph
        #     or multi-line inline code/comment on `...`; non-ASCII whitespace lines stay open paragraphs).
        if cur is None and clean and _NON_PUNCT_CHAR_RE.search(clean) is None:
            blocks.append(_make_block(lineno, 'structural', clean, raw_line))
            last_ended_open_para = False
            idx += 1
            continue

        # 18. Independent metadata key-value header line (never split an unclosed inline code/comment).
        if _META_KV_HEADER_RE.match(clean) and not _CONTRAST_START_RE.match(clean):
            if cur is None or (
                not in_quote
                and not _has_unclosed_inline_code_or_comment(cur['raw_text'])
                and not re.search(r'[,，、;；:：\-—–]$', cur['text'].rstrip())
            ):
                _flush()
                cur = _make_block(lineno, 'meta', clean, raw_line)
                last_ended_open_para = True
                idx += 1
                continue

        # 19. Paragraph continuation or new paragraph.
        if cur is not None and cur['kind'] in ('paragraph', 'meta'):
            _append_block_line(cur, clean, raw_line)
        else:
            _flush()
            cur = _make_block(lineno, 'paragraph', clean, raw_line)
        last_ended_open_para = True
        idx += 1

    ended_open = (
        fence_state is None
        and html_state is None
        and not in_indented_code
        and (
            (cur is not None and cur['kind'] in ('paragraph', 'meta'))
            or (cur is None and last_ended_open_para)
        )
    )
    _flush()
    return split_fields, blocks, ended_open


def _parse_autopsy_blocks(text: str) -> tuple[list[tuple[int, str]], list[dict]]:
    """Parse Markdown autopsy into Layer-1 split fields and Layer-2 logical blocks/paragraphs.

    Implements CommonMark 0.31.2 §4.1–§4.7, §5.1–§5.2 and GFM §4.10 block structure:
      - §4.1 thematic breaks, §4.2 ATX headings, §4.3 Setext headings (single/multi-line)
      - §4.4 indented code blocks (>=4 cols / tab stops, across internal blank lines, no para interrupt)
      - §4.5 fenced code blocks (matching char & length >= opening, backtick info-string ban)
      - §4.6 HTML blocks Types 1–7 (Types 1–5 until explicit close; Types 6–7 strictly until blank/EOF)
      - §4.7 link reference definitions (including multi-line titles) and GFM §4.10 tables
      - §5.1 blockquotes & §5.2 list items recursively parsed so nested non-prose containers keep true kind
    """
    split_fields, blocks, _ = _parse_blocks_recursive(text.splitlines(), 1)
    return split_fields, blocks


def _parse_inline_link_dest_and_title(text: str, open_paren: int) -> int | None:
    """Parse CommonMark 0.31.2 §6.5 inline link '(' dest [title] ')' starting at '('."""
    n = len(text)
    if open_paren >= n or text[open_paren] != '(':
        return None
    p = open_paren + 1
    while p < n and text[p] in (' ', '\t', '\r', '\n'):
        p += 1
    if p < n and text[p] == ')':
        return p + 1
    if p >= n:
        return None

    # 1. Link destination: <...> or bare balanced-paren token (allowing single/double quotes in bare URLs).
    if text[p] == '<':
        p += 1
        while p < n:
            ch = text[p]
            if ch == '\\' and p + 1 < n and text[p + 1] != '\n':
                p += 2
                continue
            if ch in ('<', '\n', '\r'):
                return None
            if ch == '>':
                p += 1
                break
            p += 1
        else:
            return None
    else:
        dest_start = p
        pdepth = 0
        while p < n:
            ch = text[p]
            if ch in (' ', '\t', '\r', '\n') or ord(ch) < 0x20 or ord(ch) == 0x7F:
                break
            if ch == '\\' and p + 1 < n and text[p + 1] in _ASCII_PUNCT_CHARS:
                p += 2
                continue
            if ch == '(':
                pdepth += 1
                if pdepth > 32:
                    return None
                p += 1
                continue
            if ch == ')':
                if pdepth == 0:
                    break
                pdepth -= 1
                p += 1
                continue
            p += 1
        if p == dest_start or pdepth != 0:
            return None

    ws_start = p
    while p < n and text[p] in (' ', '\t', '\r', '\n'):
        p += 1
    if p < n and text[p] == ')':
        return p + 1

    # 2. Optional link title (must be preceded by whitespace).
    if p > ws_start and p < n and text[p] in ('"', "'", '('):
        open_q = text[p]
        close_q = ')' if open_q == '(' else open_q
        p += 1
        while p < n:
            ch = text[p]
            if ch == '\\' and p + 1 < n:
                p += 2
                continue
            if open_q == '(' and ch == '(':
                return None
            if ch == close_q:
                p += 1
                break
            p += 1
        else:
            return None
        while p < n and text[p] in (' ', '\t', '\r', '\n'):
            p += 1
        if p < n and text[p] == ')':
            return p + 1
    return None


def _match_md_link_or_image(
    text: str,
    bracket_pos: int,
    *,
    defined_ref_labels: set[str] | None = None,
) -> tuple[str, int] | None:
    """Match CommonMark 0.31.2 §6.5 inline, full-ref, collapsed-ref, or shortcut-ref link/image.

    Reference links/images resolve ONLY when their normalized reference label exists in
    defined_ref_labels (preserving undefined `[a][b]` brackets as literal visible prose).
    """
    n = len(text)
    if bracket_pos >= n or text[bracket_pos] != '[':
        return None
    i = bracket_pos + 1
    depth = 1
    while i < n and depth > 0:
        ch = text[i]
        if ch == '\\' and i + 1 < n:
            i += 2
            continue
        if ch == '`':
            j = i
            while j < n and text[j] == '`':
                j += 1
            tlen = j - i
            k = j
            closed = -1
            while k < n:
                if text[k] == '`':
                    m = k
                    while m < n and text[m] == '`':
                        m += 1
                    if m - k == tlen:
                        closed = m
                        break
                    k = m
                else:
                    k += 1
            i = closed if closed != -1 else j
            continue
        if ch == '[':
            depth += 1
        elif ch == ']':
            depth -= 1
            if depth == 0:
                break
        i += 1
    if depth != 0 or i >= n or text[i] != ']':
        return None
    label = text[bracket_pos + 1:i]
    nxt = i + 1
    refs = defined_ref_labels or set()

    # 1. Inline link/image: [label](dest "title")
    if nxt < n and text[nxt] == '(':
        inline_end = _parse_inline_link_dest_and_title(text, nxt)
        if inline_end is not None:
            return (label, inline_end)

    # 2. Full or collapsed reference link/image: [label][ref] or [label][]
    followed_by_ref_bracket = False
    if nxt < n and text[nxt] == '[':
        r = nxt + 1
        valid_ref_syntax = False
        while r < n:
            ch = text[r]
            if ch == '\\' and r + 1 < n:
                r += 2
                continue
            if ch == '[':
                break
            if ch == ']':
                valid_ref_syntax = True
                break
            r += 1
        if valid_ref_syntax:
            followed_by_ref_bracket = True
            ref_raw = text[nxt + 1:r]
            lookup = _normalize_link_label(label) if ref_raw == '' else _normalize_link_label(ref_raw)
            if lookup and lookup in refs:
                return (label, r + 1)
            return None

    # 3. Shortcut reference link/image: [label] (only when label is defined in document & not followed by [...])
    if not followed_by_ref_bracket:
        norm_lbl = _normalize_link_label(label)
        if norm_lbl and norm_lbl in refs:
            return (label, i + 1)
    return None


def _scan_inline_events(
    raw_text: str,
    defined_ref_labels: set[str] | None = None,
    *,
    _depth: int = 0,
) -> list[tuple[str, str]]:
    """Scan CommonMark 0.31.2 §2.4–§2.5 & §6.3–§6.7 inline constructs left-to-right in a single pass.

    Each event is:
      - ('visible', text): unescaped ordinary visible prose (subject to Markdown emphasis stripping)
      - ('literal', text): CommonMark §2.4 backslash-escaped ASCII punctuation or §2.5 decoded HTML
        entity / numeric character reference (emitted verbatim; NEVER re-decoded by html.unescape,
        NEVER parsed as HTML tags/links/code, and NEVER stripped by Markdown emphasis removal)
      - ('sep', ' '): word-boundary separator from stripped code span / autolink / image
      - ('hidden', raw_inner): raw inner content of code span / HTML comment / CDATA / PI / script /
        style / image alt (with NO backslash unescaping inside code spans, autolinks, or raw HTML).
    """
    events: list[tuple[str, str]] = []
    vis_buf: list[str] = []

    def _flush_vis() -> None:
        if vis_buf:
            chunk = ''.join(vis_buf)
            if chunk:
                events.append(('visible', chunk))
            vis_buf.clear()

    n = len(raw_text)
    i = 0
    while i < n:
        ch = raw_text[i]
        # §2.4 Backslash escape of CommonMark ASCII punctuation -> single literal char (never re-decoded).
        if ch == '\\' and i + 1 < n and raw_text[i + 1] in _ASCII_PUNCT_CHARS:
            _flush_vis()
            events.append(('literal', raw_text[i + 1]))
            i += 2
            continue
        # §2.5 HTML entity / numeric character reference on UNESCAPED '&' only (U+0000 -> U+FFFD).
        if ch == '&':
            em = _INLINE_HTML_ENTITY_RE.match(raw_text, i)
            if em is not None:
                _flush_vis()
                decoded = html.unescape(em.group(0)).replace('\x00', '\ufffd')
                if decoded:
                    events.append(('literal', decoded))
                i = em.end()
                continue
            vis_buf.append(ch)
            i += 1
            continue
        # §6.3 Inline code spans: verbatim interior (no backslash escapes or entity decoding inside).
        if ch == '`':
            j = i
            while j < n and raw_text[j] == '`':
                j += 1
            tick_len = j - i
            k = j
            matched_end = -1
            while k < n:
                if raw_text[k] == '`':
                    m = k
                    while m < n and raw_text[m] == '`':
                        m += 1
                    if m - k == tick_len:
                        matched_end = m
                        break
                    k = m
                else:
                    k += 1
            if matched_end != -1:
                _flush_vis()
                inner = raw_text[j:matched_end - tick_len].strip()
                if inner:
                    events.append(('hidden', inner))
                events.append(('sep', ' '))
                i = matched_end
                continue
            vis_buf.append(raw_text[i:j])
            i = j
            continue
        # §6.6–§6.7 Raw HTML constructs and autolinks (no backslash escapes inside).
        if ch == '<':
            cm = _INLINE_HTML_COMMENT_RE.match(raw_text, i)
            if cm is not None:
                _flush_vis()
                tok = cm.group(0)
                if len(tok) > 7 and tok.startswith('<!--') and tok.endswith('-->'):
                    inner = tok[4:-3].strip()
                    if inner:
                        events.append(('hidden', inner))
                i = cm.end()
                continue
            cd = _INLINE_HTML_CDATA_RE.match(raw_text, i)
            if cd is not None:
                _flush_vis()
                inner = cd.group(0)[9:-3].strip()
                if inner:
                    events.append(('hidden', inner))
                i = cd.end()
                continue
            pi = _INLINE_HTML_PI_RE.match(raw_text, i)
            if pi is not None:
                _flush_vis()
                inner = pi.group(0)[2:-2].strip()
                if inner:
                    events.append(('hidden', inner))
                i = pi.end()
                continue
            dc = _INLINE_HTML_DECL_RE.match(raw_text, i)
            if dc is not None:
                _flush_vis()
                i = dc.end()
                continue
            ss = _INLINE_HTML_SCRIPT_STYLE_RE.match(raw_text, i)
            if ss is not None:
                _flush_vis()
                body = re.sub(r'^<[^>]+>|</[^>]+>$', '', ss.group(0), flags=re.S).strip()
                if body:
                    events.append(('hidden', body))
                i = ss.end()
                continue
            al = _INLINE_AUTOLINK_RE.match(raw_text, i)
            if al is not None:
                _flush_vis()
                events.append(('sep', ' '))
                i = al.end()
                continue
            ot = _INLINE_HTML_OPEN_TAG_RE.match(raw_text, i)
            if ot is not None:
                # Do NOT insert spaces when stripping inline HTML open tags (`验<span>证</span>队列`).
                i = ot.end()
                continue
            ct = _INLINE_HTML_CLOSE_TAG_RE.match(raw_text, i)
            if ct is not None:
                # Do NOT insert spaces when stripping inline HTML close tags (`锁定测<span>试</span>集`).
                i = ct.end()
                continue
            vis_buf.append(ch)
            i += 1
            continue
        if ch == '!' and i + 1 < n and raw_text[i + 1] == '[':
            img = _match_md_link_or_image(raw_text, i + 1, defined_ref_labels=defined_ref_labels)
            if img is not None:
                _flush_vis()
                alt_text = img[0].strip()
                if alt_text:
                    events.append(('hidden', alt_text))
                events.append(('sep', ' '))
                i = img[1]
                continue
        if ch == '[' and _depth < 12:
            lnk = _match_md_link_or_image(raw_text, i, defined_ref_labels=defined_ref_labels)
            if lnk is not None:
                _flush_vis()
                events.extend(_scan_inline_events(lnk[0], defined_ref_labels, _depth=_depth + 1))
                i = lnk[1]
                continue
        vis_buf.append(ch)
        i += 1
    _flush_vis()
    return events


def _strip_unescaped_md_emphasis(
    text: str,
    *,
    prev_is_word: bool = False,
    next_is_word: bool = False,
) -> str:
    """Strip unescaped Markdown emphasis markers from a 'visible' chunk without altering 'literal' tokens."""
    s = text.replace('**', '').replace('__', '').replace('~~', '').replace('`', '').replace('*', '')
    if '_' not in s:
        return s
    out: list[str] = []
    n = len(s)
    for idx, ch in enumerate(s):
        if ch != '_':
            out.append(ch)
            continue
        left_w = (s[idx - 1].isalnum() or s[idx - 1] == '_') if idx > 0 else prev_is_word
        right_w = (s[idx + 1].isalnum() or s[idx + 1] == '_') if idx + 1 < n else next_is_word
        if left_w and right_w:
            out.append(ch)
    return ''.join(out)


def _render_events_with_hidden_offsets(
    events: list[tuple[str, str]],
) -> tuple[str, list[tuple[int, str]]]:
    """Render inline events into normalized visible prose and exact character offsets of hidden spans.

    Any visible token emitted before a hidden span finishes at `<= hidden_offset`, while any visible
    token emitted after that hidden span starts at `>= hidden_offset`. Thus a validation antecedent
    match `val_match` strictly precedes a hidden span iff `val_match.end() <= hidden_offset`.
    """
    vis_items: list[tuple[int, str, str]] = [
        (idx, etype, val) for idx, (etype, val) in enumerate(events) if etype != 'hidden'
    ]
    rendered_by_idx: dict[int, str] = {}
    for pos_i, (ev_idx, etype, val) in enumerate(vis_items):
        if etype == 'sep':
            rendered_by_idx[ev_idx] = ' '
        elif etype == 'literal':
            rendered_by_idx[ev_idx] = val
        else:
            prev_ch = ''
            if pos_i > 0:
                prev_et, prev_v = vis_items[pos_i - 1][1], vis_items[pos_i - 1][2]
                if prev_et != 'sep' and prev_v:
                    prev_ch = prev_v[-1]
            next_ch = ''
            if pos_i + 1 < len(vis_items):
                next_et, next_v = vis_items[pos_i + 1][1], vis_items[pos_i + 1][2]
                if next_et != 'sep' and next_v:
                    next_ch = next_v[0]
            rendered_by_idx[ev_idx] = _strip_unescaped_md_emphasis(
                val,
                prev_is_word=bool(prev_ch and (prev_ch.isalnum() or prev_ch == '_')),
                next_is_word=bool(next_ch and (next_ch.isalnum() or next_ch == '_')),
            )

    out_chars: list[str] = []
    pending_space = False
    hidden_anchors: list[tuple[int, str]] = []

    for ev_idx, (etype, val) in enumerate(events):
        if etype == 'hidden':
            hidden_anchors.append((len(out_chars), val))
            continue
        piece = rendered_by_idx.get(ev_idx, '')
        for ch in piece:
            if ch.isspace():
                if out_chars:
                    pending_space = True
            else:
                if pending_space:
                    out_chars.append(' ')
                    pending_space = False
                out_chars.append(ch)

    return ''.join(out_chars), hidden_anchors


def _events_to_visible_prose(events: list[tuple[str, str]]) -> str:
    visible_text, _ = _render_events_with_hidden_offsets(events)
    return visible_text


def _extract_visible_prose(raw_text: str, defined_ref_labels: set[str] | None = None) -> str:
    """Extract rendered visible prose per CommonMark 0.31.2 §2.4–§2.5 & §6.3–§6.7."""
    return _events_to_visible_prose(_scan_inline_events(raw_text, defined_ref_labels))


def _extract_inline_hidden_snippets(raw_text: str, defined_ref_labels: set[str] | None = None) -> list[str]:
    """Extract raw inner text of hidden inline spans (code/HTML comments/PIs/images) for Fail-Closed audit."""
    return [val for etype, val in _scan_inline_events(raw_text, defined_ref_labels) if etype == 'hidden' and val]


class _SpanMatch:
    """Minimal match-like span object supporting .start(), .end(), and .group()."""

    __slots__ = ('_start', '_end', '_text')

    def __init__(self, start: int, end: int, text: str) -> None:
        self._start = start
        self._end = end
        self._text = text

    def start(self) -> int:
        return self._start

    def end(self) -> int:
        return self._end

    def group(self, idx: int = 0) -> str:
        if idx != 0:
            raise IndexError(idx)
        return self._text


def _match_val_holdout_suffix(suffix: str, *, is_zh: bool) -> tuple[int, bool]:
    """Return (length, is_appositive) of an explicit validation-only qualifier right after holdout noun."""
    m_p = (_VAL_HOLDOUT_SUFFIX_ZH_PAREN_RE if is_zh else _VAL_HOLDOUT_SUFFIX_EN_PAREN_RE).match(suffix)
    if m_p is not None:
        inner = m_p.group(1)
        if _VAL_HOLDOUT_INNER_VAL_RE.search(inner) is not None and _VAL_HOLDOUT_INNER_FORBID_RE.search(inner) is None:
            return (m_p.end(), False)
        return (0, False)
    m_a = (_VAL_HOLDOUT_SUFFIX_ZH_APPOS_RE if is_zh else _VAL_HOLDOUT_SUFFIX_EN_APPOS_RE).match(suffix)
    if m_a is not None:
        return (m_a.end(), True)
    return (0, False)


def _iter_body_test_mentions(text: str) -> list[re.Match]:
    """Return matches of _BODY_TEST_MENTION_RE excluding statistical tests and explicit validation holdouts."""
    hits: list[re.Match] = []
    for m in _BODY_TEST_MENTION_RE.finditer(text):
        tok = m.group(0)
        tok_low = tok.lower()
        prefix = text[:m.start()]
        suffix = text[m.end():]
        if (
            tok_low.startswith('test')
            and _TEST_DATASET_OR_PRED_SUFFIX_EN_RE.match(tok_low) is None
            and _STAT_TEST_PREFIX_EN_RE.search(prefix) is not None
        ):
            continue
        if (
            tok.startswith('测试')
            and _TEST_DATASET_OR_PRED_SUFFIX_ZH_RE.match(tok) is None
            and _STAT_TEST_PREFIX_ZH_RE.search(prefix) is not None
        ):
            continue
        if tok_low.startswith(('held', 'hold')) and 'test' not in tok_low:
            if (
                _VAL_HOLDOUT_PREFIX_EN_RE.search(prefix) is not None
                or _match_val_holdout_suffix(suffix, is_zh=False)[0] > 0
            ):
                continue
        if tok.startswith('留出') and '测试' not in tok:
            if (
                _VAL_HOLDOUT_PREFIX_ZH_RE.search(prefix) is not None
                or _match_val_holdout_suffix(suffix, is_zh=True)[0] > 0
            ):
                continue
        hits.append(m)
    return hits


def _has_body_test_mention(text: str) -> bool:
    return bool(_iter_body_test_mentions(text))


def _find_first_valid_val_antecedent(visible_text: str) -> _SpanMatch | re.Match | None:
    """Return the earliest non-negated, non-pending validation-dataset antecedent span, or None.

    Recognizes both explicit validation dataset nouns (`validation cohort`, `验证队列`) and
    holdout cohort nouns explicitly qualified as validation via parenthetical/appositive
    (`held-out cohort (our validation split)`, `留出队列（验证集）`) as full noun-phrase spans so
    preceding/following negation applies accurately to the whole subject.
    """
    holdout_spans: list[tuple[int, int, bool]] = []
    for hm in _HOLDOUT_NOUN_EN_RE.finditer(visible_text):
        suf_len, is_appos = _match_val_holdout_suffix(visible_text[hm.end():], is_zh=False)
        if suf_len > 0:
            holdout_spans.append((hm.start(), hm.end() + suf_len, is_appos))
    for hm in _HOLDOUT_NOUN_ZH_RE.finditer(visible_text):
        suf_len, is_appos = _match_val_holdout_suffix(visible_text[hm.end():], is_zh=True)
        if suf_len > 0:
            holdout_spans.append((hm.start(), hm.end() + suf_len, is_appos))

    candidates: list[tuple[int, int, bool]] = list(holdout_spans)
    for m in _VAL_ANTECEDENT_RE.finditer(visible_text):
        if any(hs <= m.start() and m.end() <= he for hs, he, _ in holdout_spans):
            continue
        candidates.append((m.start(), m.end(), False))
    candidates.sort(key=lambda item: (item[0], -item[1]))

    for start, end, is_appos in candidates:
        left_parts = _CLAUSE_SPLIT_RE.split(visible_text[:start])
        local_left = left_parts[-1] if left_parts else ''
        raw_right = visible_text[end:]
        if is_appos:
            m_close = _APPOS_CLOSE_COMMA_NOT_CONJ_RE.match(raw_right)
            if m_close is not None:
                raw_right = ' ' + raw_right[m_close.end():]
        right_parts = _CLAUSE_SPLIT_RE.split(raw_right)
        local_right = right_parts[0] if right_parts else ''
        bm = _VAL_RIGHT_CLAUSE_BOUNDARY_RE.search(local_right)
        if bm is not None:
            local_right = local_right[:bm.start()]
        if _VAL_NEG_LEFT_RE.search(local_left) is not None:
            continue
        if _VAL_NEG_RIGHT_RE.search(local_right) is not None:
            continue
        return _SpanMatch(start, end, visible_text[start:end])
    return None


def _iter_spans_by_regex(text: str, split_re: re.Pattern) -> list[tuple[int, int]]:
    """Split text on split_re returning trimmed (start, end) character offsets."""
    spans: list[tuple[int, int]] = []
    pos = 0
    for sep in split_re.finditer(text):
        seg_start, seg_end = pos, sep.start()
        while seg_start < seg_end and text[seg_start].isspace():
            seg_start += 1
        while seg_end > seg_start and text[seg_end - 1].isspace():
            seg_end -= 1
        if seg_end > seg_start:
            spans.append((seg_start, seg_end))
        pos = sep.end()
    seg_start, seg_end = pos, len(text)
    while seg_start < seg_end and text[seg_start].isspace():
        seg_start += 1
    while seg_end > seg_start and text[seg_end - 1].isspace():
        seg_end -= 1
    if seg_end > seg_start:
        spans.append((seg_start, seg_end))
    return spans


def _iter_sentence_spans(text: str) -> list[tuple[int, int]]:
    """Split text on _SENTENCE_SPLIT_RE returning trimmed (start, end) character offsets."""
    return _iter_spans_by_regex(text, _SENTENCE_SPLIT_RE)


def _trim_span(text: str, start: int, end: int) -> tuple[int, int] | None:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return (start, end) if end > start else None


def _paren_depth_at(text: str, idx: int) -> int:
    depth = 0
    for ch in text[:idx]:
        if ch in '（(':
            depth += 1
        elif ch in '）)' and depth > 0:
            depth -= 1
    return depth


def _is_distinct_val_vs_test_split(left_txt: str, right_txt: str) -> bool:
    """Return True iff one side mentions locked test and the other has a valid validation antecedent without test."""
    l_test = _has_body_test_mention(left_txt)
    r_test = _has_body_test_mention(right_txt)
    if l_test == r_test:
        return False
    val_side = right_txt if l_test else left_txt
    return _find_first_valid_val_antecedent(val_side) is not None


def _split_sentence_clause_spans(text: str, s_start: int, s_end: int, depth: int = 0) -> list[tuple[int, int]]:
    """Split a sentence span on explicit validation-vs-test subject-switching clauses (comma or comma-less)."""
    trimmed = _trim_span(text, s_start, s_end)
    if trimmed is None:
        return []
    s_start, s_end = trimmed
    if depth >= 4:
        return [(s_start, s_end)]
    sent = text[s_start:s_end]

    # 1. Fronted subordinate clause: "While <clause1>, <clause2>" / "Whereas <clause1>, <clause2>"
    #    (optionally preceded by a metadata prefix like "Note: ").
    lead_off = 0
    meta_m = _META_KV_HEADER_RE.match(sent)
    if meta_m is not None:
        lead_off = meta_m.end()
        while lead_off < len(sent) and sent[lead_off].isspace():
            lead_off += 1
    fm = _CLAUSE_FRONTED_SUBORD_RE.match(sent[lead_off:])
    if fm is not None:
        body_off = lead_off + fm.end()
        pdepth = 0
        for rel_i in range(body_off, len(sent)):
            ch = sent[rel_i]
            if ch in '（(':
                pdepth += 1
            elif ch in '）)' and pdepth > 0:
                pdepth -= 1
            elif ch == ',' and pdepth == 0:
                left_txt = sent[body_off:rel_i]
                right_txt = sent[rel_i + 1:]
                if _is_distinct_val_vs_test_split(left_txt, right_txt):
                    out: list[tuple[int, int]] = []
                    left_span = _trim_span(text, s_start + body_off, s_start + rel_i)
                    if left_span is not None:
                        out.append(left_span)
                    out.extend(_split_sentence_clause_spans(text, s_start + rel_i + 1, s_end, depth + 1))
                    return out

    # 2. Mid-sentence subject-switching conjunctions (comma-less or comma-separated while/whereas,
    #    comma-separated and/but, Chinese comma-less or comma-separated 而, and Chinese comma-separated 但/且/并/同时).
    for m in _CLAUSE_MID_SPLIT_RE.finditer(sent):
        if _paren_depth_at(sent, m.start()) > 0:
            continue
        left_txt = sent[:m.start()]
        right_txt = sent[m.end():]
        sep_low = m.group(0).lower()
        if ('while' in sep_low or 'whereas' in sep_low) and _CLAUSE_RESTRICT_LEFT_EN_RE.search(left_txt) is not None:
            continue
        if '而' in m.group(0) and _CLAUSE_RESTRICT_LEFT_ZH_RE.search(left_txt) is not None:
            continue
        if _is_distinct_val_vs_test_split(left_txt, right_txt):
            out = []
            left_span = _trim_span(text, s_start, s_start + m.start())
            if left_span is not None:
                out.append(left_span)
            out.extend(_split_sentence_clause_spans(text, s_start + m.end(), s_end, depth + 1))
            return out

    return [(s_start, s_end)]


def _iter_clause_spans(text: str) -> list[tuple[int, int]]:
    """Split text at sentence/semicolon and subject-switching contrast/coordination boundaries."""
    spans: list[tuple[int, int]] = []
    for s_start, s_end in _iter_sentence_spans(text):
        spans.extend(_split_sentence_clause_spans(text, s_start, s_end))
    return spans


def _find_earliest_backref_in_text(
    text: str,
    *,
    is_already_visible: bool = False,
) -> tuple[int, str] | None:
    """Return (char_offset, hit_snippet) of the earliest unanchored back-reference usage in text.

    Works regardless of leading adverbials, commas, or mid-sentence placement (no sentence-start
    anchoring for cohort/pronoun back-references).
    """
    scan_text = text if is_already_visible else _HTML_TAG_STRIP_RE.sub(' ', text)
    best_pos: int | None = None
    best_hit: str | None = None

    def _record(pos: int, hit: str) -> None:
        nonlocal best_pos, best_hit
        if best_pos is None or pos < best_pos:
            best_pos = pos
            best_hit = hit

    for s_start, s_end in _iter_sentence_spans(scan_text):
        sent = scan_text[s_start:s_end]
        lead_m = _LINE_PREFIX_STRIP_RE.match(sent)
        off = lead_m.end() if lead_m is not None else 0
        meta_m = _META_KV_HEADER_RE.match(sent[off:])
        if meta_m is not None:
            off += meta_m.end()
        while off < len(sent) and sent[off].isspace():
            off += 1
        probe = sent[off:]
        if not probe:
            continue
        probe_start = s_start + off
        snippet = probe[:60].strip()

        # 1. Unanchored pronoun / cohort back-reference anywhere in the sentence + affirmative usage.
        pm_bare = _BACKREF_PHRASE_RE.search(probe)
        if pm_bare is not None and _CROSS_PARA_USE_RE.search(probe) is not None:
            _record(probe_start + pm_bare.start(), snippet)

        # 2. Contrast / additive sentence lead (with broader pronoun backref or affirmative use predicate).
        if _CROSS_PARA_LEAD_RE.match(probe) is not None:
            pm_lead = _PRONOUN_BACKREF_RE.search(probe)
            if pm_lead is not None:
                if _CROSS_PARA_USE_RE.search(probe) is not None:
                    _record(probe_start + pm_lead.start(), snippet)
            else:
                am = _SENTENCE_AFFIRMATIVE_USE_RE.search(probe)
                if am is not None:
                    _record(probe_start + am.start(), snippet)

    if best_pos is None or best_hit is None:
        return None
    return (best_pos, best_hit)


def _find_cross_paragraph_backref(
    block_text: str,
    *,
    prev_block_had_test: bool,
    visible_probe_text: str | None = None,
    defined_ref_labels: set[str] | None = None,
    allow_val_reset: bool = True,
    is_already_visible: bool = False,
) -> str | None:
    """Detect contrast or unanchored pronoun back-reference usage while test-set context is active.

    Enforces strict left-to-right character-offset causality: compares the earliest back-reference
    offset `backref_pos` against the first non-negated visible validation antecedent `val_match`
    (when `allow_val_reset=True`). Any back-reference occurring when `val_match is None` or
    `backref_pos < val_match.end()` is rejected.
    """
    if not prev_block_had_test:
        return None
    if not allow_val_reset:
        res = _find_earliest_backref_in_text(block_text, is_already_visible=is_already_visible)
        return res[1] if res is not None else None
    vis = (
        visible_probe_text
        if visible_probe_text is not None
        else (block_text if is_already_visible else _extract_visible_prose(block_text, defined_ref_labels))
    )
    if not vis:
        return None
    val_match = _find_first_valid_val_antecedent(vis)
    res = _find_earliest_backref_in_text(vis, is_already_visible=True)
    if res is not None:
        backref_pos, hit = res
        if val_match is None or backref_pos < val_match.end():
            return hit
    return None


def _raise_backref_error(lineno: int, backref_hit: str, para: str) -> None:
    raise GateError(
        f'val_error_autopsy.md 第 {lineno} 行紧接测试集提及段落后出现转折或代词回指正向使用'
        f'（命中: "{backref_hit}"，段落: "{para}"）；'
        'Step 1.5 必须 100% 仅基于验证集，严禁跨行或跨段回指使用锁定测试集或其预测结果'
    )


def _audit_test_mention_text(audit_text: str, lineno: int) -> None:
    """Enforce Layer-2 full-scope zero-touch conditions (a)–(e) on any text mentioning locked test."""
    # (a) Double negation or syntactic reversed-exclusion negation anywhere in the logical paragraph.
    dm = _SENTENCE_DOUBLE_OR_REVERSED_NEG_RE.search(audit_text)
    rev_hit = dm.group(0) if dm is not None else _find_reversed_exclusion(audit_text)
    if rev_hit is not None:
        raise GateError(
            f'val_error_autopsy.md 第 {lineno} 行对测试集提及存在双重否定或反向排除否定'
            f'（命中: "{rev_hit}"，段落: "{audit_text}"）；'
            'Step 1.5 必须 100% 仅基于验证集，全流程零触碰锁定测试集'
        )

    # (b) Contrast / restriction / exception conjunction anywhere in the logical paragraph.
    contrast_hit = _find_sentence_contrast(audit_text)
    if contrast_hit is not None:
        raise GateError(
            f'val_error_autopsy.md 第 {lineno} 行含测试集提及的逻辑段落存在转折/限定/例外措辞'
            f'（命中: "{contrast_hit}"，段落: "{audit_text}"）；'
            'Step 1.5 禁止在测试集声明中使用转折或限定用途，须为无条件全流程零触碰声明'
        )

    # (c) Narrow stage-only or object-only negation anywhere in the logical paragraph.
    nm = _SENTENCE_NARROW_SCOPE_NEG_RE.search(audit_text)
    if nm is not None:
        raise GateError(
            f'val_error_autopsy.md 第 {lineno} 行仅做窄阶段/窄对象否定而非全流程零触碰'
            f'（命中: "{nm.group(0)}"，段落: "{audit_text}"）；'
            'Step 1.5 禁止仅声明未用于训练或未使用标签，须明确全流程零触碰锁定测试集'
        )

    # (d) Affirmative usage / tuning / selection / calibration / distribution predicate anywhere in the paragraph.
    am = _SENTENCE_AFFIRMATIVE_USE_RE.search(audit_text)
    if am is not None:
        raise GateError(
            f'val_error_autopsy.md 第 {lineno} 行含测试集提及的逻辑段落存在正向使用/调优/分布筛选谓词'
            f'（命中: "{am.group(0)}"，段落: "{audit_text}"）；'
            'Step 1.5 必须 100% 仅基于验证集，严禁将锁定测试集或其预测用于任何分析或阈值筛选'
        )

    # (e) Every occurrence in every sentence of the logical paragraph must carry an explicit full-scope zero-touch assertion.
    sentences = [seg.strip() for seg in _SENTENCE_SPLIT_RE.split(audit_text) if seg and seg.strip()]
    for sent in sentences:
        matches = _iter_body_test_mentions(sent)
        if not matches:
            continue
        for idx, m in enumerate(matches):
            prev_end = matches[idx - 1].end() if idx > 0 else 0
            next_start = matches[idx + 1].start() if idx + 1 < len(matches) else len(sent)
            raw_left = sent[prev_end:m.start()]
            raw_right = sent[m.end():next_start]

            left_parts = _LOCAL_HARD_BOUNDARY_RE.split(raw_left)
            local_left = left_parts[-1] if left_parts else ''
            right_parts = _LOCAL_HARD_BOUNDARY_RE.split(raw_right)
            local_right = right_parts[0] if right_parts else ''
            snippet = sent[max(0, m.start() - 18):min(len(sent), m.end() + 18)].strip()

            left_ok = False
            neg_matches = list(_LOCAL_ZERO_TOUCH_NEG_RE.finditer(local_left))
            if neg_matches and _find_reversed_exclusion(local_left) is None:
                last_neg = neg_matches[-1]
                tail = local_left[last_neg.end():]
                if len(tail) <= _MAX_NEG_TO_MATCH_GAP and not _INTERVENING_AFFIRMATIVE_VERB_RE.search(tail):
                    left_ok = True

            if (
                not left_ok
                and re.search(r'(?:无|零)\s*$', local_left)
                and not _LEFT_AFFIRMATIVE_OR_PREP_RE.search(local_left)
                and re.match(r'^\s*(?:泄漏|泄露|触碰|接触|使用|读取|访问|混入|污染)', local_right)
            ):
                left_ok = True

            if not left_ok:
                prep_m = _NEGATED_PREP_LEFT_RE.search(local_left)
                if (
                    prep_m is not None
                    and not _LEFT_AFFIRMATIVE_OR_PREP_RE.search(local_left[:prep_m.start()])
                    and _NEGATED_PREP_RIGHT_ACTION_RE.match(local_right.strip()) is not None
                ):
                    left_ok = True

            passive_ok = False
            if not left_ok:
                left_clean_for_passive = (
                    not _LEFT_AFFIRMATIVE_OR_PREP_RE.search(local_left)
                    and not _SOURCE_KEY_BEFORE_COLON_RE.search(raw_left)
                )
                if left_clean_for_passive and (
                    _PASSIVE_RIGHT_ZERO_TOUCH_RE.search(local_right) is not None
                    or _PASSIVE_RIGHT_PAREN_ZERO_TOUCH_RE.match(raw_right) is not None
                ):
                    passive_ok = True

            if not (left_ok or passive_ok):
                raise GateError(
                    f'val_error_autopsy.md 第 {lineno} 行提及测试集缺少明确的全范围零触碰否定声明'
                    f'（命中: "{m.group(0)}"，局部上下文: "{snippet}"）；'
                    'Step 1.5 必须 100% 仅基于验证集，零触碰锁定测试集'
                )


def _validate_body_test_occurrences(blocks: list[dict]) -> None:
    """Layer 2: Logical-paragraph + sentence default-deny zero-touch allowlist across the document.

    Two-pass document-wide CommonMark 0.31.2 §4–§6 + GFM §4.10 audit:
      - Pass-1 collects all normalized §4.7 link reference labels across the entire document.
      - Pass-2 runs dual-path Fail-Closed locked-test mention & backref checks across BOTH raw/hidden
        text AND unified unwrapped/entity-decoded visible text (closing entity/link/tag-split
        obfuscations and rich-text GFM table cells).
      - Strictly enforces left-to-right text causality within blocks: hidden code/comment backrefs
        and earlier bare pronouns are audited before any later validation mention can reset
        prev_block_had_test.
      - Validation-Antecedent Reset Rule: ONLY genuine top-level visible prose blocks
        (paragraph / pure-prose list / meta) that explicitly establish a validation-set antecedent
        clear prev_block_had_test.
    """
    defined_ref_labels: set[str] = {
        b['ref_label']
        for b in blocks
        if b.get('kind') == 'link_ref' and b.get('ref_label')
    }
    prev_block_had_test = False

    for block in blocks:
        para = block['text']
        raw_text = block.get('raw_text', para)
        raw_lines = block.get('raw_lines') or raw_text.splitlines()
        lineno = block['lineno']
        if not para and _is_blank_line(raw_text):
            continue

        if block.get('is_split_field'):
            prev_block_had_test = _has_body_test_mention(para)
            continue

        kind = block.get('kind')
        can_reset_antecedent = kind in ('paragraph', 'list', 'meta')
        events = _scan_inline_events(raw_text, defined_ref_labels)
        visible_full, hidden_anchors = _render_events_with_hidden_offsets(events)

        raw_has_test = _has_body_test_mention(para)
        vis_has_test = _has_body_test_mention(visible_full)
        # Also audit decoded/unwrapped table cells for test mentions.
        table_cell_texts: list[str] = []
        if kind == 'table':
            for rline in raw_lines:
                if _is_blank_line(rline):
                    continue
                if '|' in rline:
                    for cell in _split_gfm_table_cells(rline):
                        c_raw = cell.strip()
                        if c_raw:
                            table_cell_texts.append(c_raw)
                            c_vis = _extract_visible_prose(c_raw, defined_ref_labels)
                            if c_vis and c_vis != c_raw:
                                table_cell_texts.append(c_vis)
                else:
                    c_vis = _extract_visible_prose(rline, defined_ref_labels)
                    if c_vis:
                        table_cell_texts.append(c_vis)
        cell_has_test = any(_has_body_test_mention(ct) for ct in table_cell_texts)

        if not (raw_has_test or vis_has_test or cell_has_test):
            if not can_reset_antecedent:
                if prev_block_had_test:
                    # Non-prose blocks NEVER reset prev_block_had_test, and every block/sentence/line/
                    # unwrapped table cell inside them is scanned Fail-Closed (allow_val_reset=False).
                    candidates: list[tuple[str, bool]] = [(para, False)]
                    if visible_full and visible_full != para:
                        candidates.append((visible_full, True))
                    for rline in raw_lines:
                        if _is_blank_line(rline):
                            continue
                        candidates.append((rline, False))
                        rline_vis = _extract_visible_prose(rline, defined_ref_labels)
                        if rline_vis and rline_vis != rline:
                            candidates.append((rline_vis, True))
                    for ct in table_cell_texts:
                        candidates.append((ct, False))
                    for cand, is_vis in candidates:
                        hit = _find_cross_paragraph_backref(
                            cand,
                            prev_block_had_test=True,
                            defined_ref_labels=defined_ref_labels,
                            allow_val_reset=False,
                            is_already_visible=is_vis,
                        )
                        if hit is not None:
                            _raise_backref_error(lineno, hit, para)
                continue

            # Genuine top-level prose block: enforce STRICT left-to-right offset causality across
            # visible prose and hidden inline spans relative to the earliest non-negated validation antecedent.
            active_test = prev_block_had_test
            if active_test:
                val_match = _find_first_valid_val_antecedent(visible_full)
                val_ready_pos = val_match.end() if val_match is not None else None

                earliest_pos: int | None = None
                earliest_hit: str | None = None

                # 1. Earliest unanchored back-reference in rendered visible prose (any sentence / mid-sentence).
                vis_res = _find_earliest_backref_in_text(visible_full, is_already_visible=True)
                if vis_res is not None:
                    earliest_pos, earliest_hit = vis_res

                # 2. Earliest hidden inline span (code / HTML comment / PI / CDATA / image alt) containing a backref.
                for h_pos, hidden_val in hidden_anchors:
                    if val_ready_pos is not None and h_pos >= val_ready_pos:
                        continue
                    hidden_probes: list[tuple[str, bool]] = [(hidden_val, False)]
                    hidden_vis = _extract_visible_prose(hidden_val, defined_ref_labels)
                    if hidden_vis and hidden_vis != hidden_val:
                        hidden_probes.append((hidden_vis, True))
                    for hp, is_vis in hidden_probes:
                        h_res = _find_earliest_backref_in_text(hp, is_already_visible=is_vis)
                        if h_res is not None:
                            if earliest_pos is None or h_pos < earliest_pos:
                                earliest_pos = h_pos
                                earliest_hit = h_res[1]
                            break

                # Reject whenever ANY back-reference appears before a valid non-negated validation antecedent.
                if earliest_pos is not None and earliest_hit is not None:
                    if val_ready_pos is None or earliest_pos < val_ready_pos:
                        _raise_backref_error(lineno, earliest_hit, para)

                if val_match is not None:
                    # Valid non-negated validation antecedent strictly precedes all backrefs in this block.
                    active_test = False
                else:
                    # Fail-Closed fallback on raw/delimiter-stripped block when no visible antecedent cleared it.
                    raw_res = _find_earliest_backref_in_text(para, is_already_visible=False)
                    if raw_res is not None:
                        _raise_backref_error(lineno, raw_res[1], para)
            prev_block_had_test = active_test
            continue

        # Block contains at least one test-set / test-metric / holdout-cohort mention.
        if can_reset_antecedent:
            # Clause-level subject attribution for top-level prose blocks:
            # allows an explicit validation-set threshold/analysis clause to coexist with an
            # independent full-scope locked-test zero-touch clause separated by ';'/sentence
            # boundary or explicit subject-switching coordination, while strictly rejecting any
            # test-mentioning clause violation, post-test backref, or unattributed cutoff/usage.
            def _audit_hidden_backref(hidden_val: str) -> None:
                hidden_probes: list[tuple[str, bool]] = [(hidden_val, False)]
                hidden_vis = _extract_visible_prose(hidden_val, defined_ref_labels)
                if hidden_vis and hidden_vis != hidden_val:
                    hidden_probes.append((hidden_vis, True))
                for hp, is_vis in hidden_probes:
                    h_res = _find_earliest_backref_in_text(hp, is_already_visible=is_vis)
                    if h_res is not None:
                        _raise_backref_error(lineno, h_res[1], para)

            def _audit_prose_clauses(
                text_to_audit: str,
                *,
                is_vis: bool,
                anchors: list[tuple[int, str]] | None = None,
                init_active: bool = False,
            ) -> bool:
                clause_spans = _iter_clause_spans(text_to_audit)
                active = init_active
                h_idx = 0
                h_list = anchors or []
                for c_start, c_end in clause_spans:
                    while h_idx < len(h_list) and h_list[h_idx][0] <= c_start:
                        if active:
                            _audit_hidden_backref(h_list[h_idx][1])
                        h_idx += 1
                    clause = text_to_audit[c_start:c_end]
                    if _has_body_test_mention(clause):
                        _audit_test_mention_text(clause, lineno)
                        active = True
                        while h_idx < len(h_list) and h_list[h_idx][0] <= c_end:
                            _audit_hidden_backref(h_list[h_idx][1])
                            h_idx += 1
                        continue
                    c_val = _find_first_valid_val_antecedent(clause) if is_vis else None
                    c_val_end_abs = (c_start + c_val.end()) if c_val is not None else None
                    while h_idx < len(h_list) and h_list[h_idx][0] <= c_end:
                        h_pos, h_val = h_list[h_idx]
                        if active and (c_val_end_abs is None or h_pos < c_val_end_abs):
                            _audit_hidden_backref(h_val)
                        h_idx += 1
                    if active:
                        b_res = _find_earliest_backref_in_text(clause, is_already_visible=is_vis)
                        if b_res is not None and (c_val is None or b_res[0] < c_val.end()):
                            _raise_backref_error(lineno, b_res[1], para)
                    if c_val is not None:
                        active = False
                    else:
                        # Unattributed clause in a test-mentioning block cannot carry affirmative tuning/cutoff.
                        am = _SENTENCE_AFFIRMATIVE_USE_RE.search(clause)
                        if am is not None:
                            raise GateError(
                                f'val_error_autopsy.md 第 {lineno} 行含测试集提及的逻辑段落存在未明确归属验证集的正向使用/调优/阈值筛选谓词'
                                f'（命中: "{am.group(0)}"，段落: "{para}"）；'
                                'Step 1.5 必须 100% 仅基于验证集，严禁将锁定测试集或其预测用于任何分析或阈值筛选'
                            )
                        if active:
                            c_hit = _find_sentence_contrast(clause)
                            if c_hit is not None:
                                _raise_backref_error(lineno, c_hit, para)
                while h_idx < len(h_list):
                    if active:
                        _audit_hidden_backref(h_list[h_idx][1])
                    h_idx += 1
                return active

            vis_end_active = prev_block_had_test
            if vis_has_test:
                vis_end_active = _audit_prose_clauses(
                    visible_full, is_vis=True, anchors=hidden_anchors, init_active=prev_block_had_test,
                )
            if raw_has_test and (not vis_has_test or para != visible_full):
                # Audit any raw/hidden test mentions (e.g. inline code/comment) strictly fail-closed;
                # only genuine visible validation clauses can excuse a sibling clause.
                for c_start, c_end in _iter_clause_spans(para):
                    raw_clause = para[c_start:c_end]
                    if _has_body_test_mention(raw_clause):
                        _audit_test_mention_text(raw_clause, lineno)
                if not vis_has_test:
                    vis_end_active = True
            prev_block_had_test = vis_end_active
            continue

        prev_block_had_test = True

        # Non-prose block: dual-path Layer-2 full-scope zero-touch audit on raw/cleaned, visible, and table cells.
        audited_texts: list[str] = []
        if raw_has_test:
            audited_texts.append(para)
        if vis_has_test and visible_full not in audited_texts:
            audited_texts.append(visible_full)
        for ct in table_cell_texts:
            if _has_body_test_mention(ct) and ct not in audited_texts:
                audited_texts.append(ct)
        for audit_text in audited_texts:
            _audit_test_mention_text(audit_text, lineno)


def normalize_single_innovation_axis(raw, label: str = 'innovation_axis') -> str:
    """Validate and normalize a single innovation axis under the 4-axis single-ownership rule."""
    require(
        isinstance(raw, str) and raw.strip(),
        f'{label} 必须为非空字符串（四轴单归属：problem / data / method / clinical_validation）',
    )
    text = raw.strip()
    require(
        not _MULTI_AXIS_SPLIT_RE.search(text),
        f'{label} 违反四轴单归属规则：同一改动仅允许归属单一轴，禁止合并/多轴标注 ({text})',
    )
    key = re.sub(r'[\s\-]+', '_', text.lower()).strip('_')
    # Also accept parenthesized display form like "方法轴 (method)" if both refer to the same axis.
    m_paren = re.fullmatch(r'([^\(\)（）]+)[\(（]([^\(\)（）]+)[\)）]', text)
    if m_paren:
        left = re.sub(r'[\s\-]+', '_', m_paren.group(1).strip().lower()).strip('_')
        right = re.sub(r'[\s\-]+', '_', m_paren.group(2).strip().lower()).strip('_')
        a_left = _AXIS_ALIASES.get(left)
        a_right = _AXIS_ALIASES.get(right)
        if a_left and a_right and a_left == a_right:
            return a_left
        raise GateError(f'{label} 括号内外指向不一致或非有效单轴: {text}')
    canonical = _AXIS_ALIASES.get(key)
    require(
        canonical is not None,
        f'{label} 必须属于四轴之一（problem/问题轴、data/数据轴、method/方法轴、clinical_validation/临床验证轴），收到: {text}',
    )
    return canonical


def axis_display_label(axis: str | None) -> str:
    if not axis:
        return '—'
    return AXIS_LABELS.get(axis, axis)


def validate_medai_gates_config(cfg: dict) -> dict:
    """Validate optional top-level medai_gates block; defaults all flags to False for legacy compatibility."""
    raw = cfg.get('medai_gates')
    defaults = {
        'require_val_error_autopsy': False,
        'require_revise_binding': False,
        'require_ablation_binding': False,
        'track': None,
    }
    if raw is None:
        return defaults
    require(isinstance(raw, dict), 'medai_gates 必须为 JSON 对象或 null')
    out = dict(defaults)
    for flag in ('require_val_error_autopsy', 'require_revise_binding', 'require_ablation_binding'):
        if flag in raw and raw[flag] is not None:
            require(isinstance(raw[flag], bool), f'medai_gates.{flag} 必须为布尔值')
            out[flag] = raw[flag]
    if raw.get('track') is not None:
        tr = str(raw['track']).strip()
        require(tr in MEDAI_TRACKS, f'medai_gates.track 必须属于 {MEDAI_TRACKS}，收到: {tr}')
        out['track'] = tr
    return out


def _extract_ground_truth_occlusion_control(
    raw,
    entry_id: str,
    by_id: dict[str, dict],
    *,
    allow_unfinished_evidence: bool = False,
) -> dict:
    if isinstance(raw, str) and raw.strip():
        cid = raw.strip()
        require(cid in by_id and cid != entry_id,
                f'entry[{entry_id}].required_controls.ground_truth_occlusion_control 必须指向其他有效条目 id: {cid}')
        return {'kind': 'control_entry', 'control_entry': cid, 'evidence': None, 'evidence_unfinished': False}
    if isinstance(raw, dict):
        kind = str(raw.get('kind') or '').strip()
        require(
            kind in ('known_gt_occlusion', 'simulated_degradation_restoration'),
            f'entry[{entry_id}].required_controls.ground_truth_occlusion_control.kind 须为 '
            'known_gt_occlusion 或 simulated_degradation_restoration',
        )
        cid = raw.get('control_entry')
        ev = raw.get('evidence')
        ev_unfinished = False
        if cid is not None:
            require(isinstance(cid, str) and cid.strip() and cid.strip() in by_id and cid.strip() != entry_id,
                    f'entry[{entry_id}] 的 ground_truth_occlusion_control.control_entry 无效: {cid}')
            cid = cid.strip()
        if ev is not None:
            require(isinstance(ev, str) and ev.strip(),
                    f'entry[{entry_id}] 的 ground_truth_occlusion_control.evidence 必须为非空字符串')
            ev = ev.strip()
            ev_unfinished = _UNFINISHED_EVIDENCE_RE.search(ev) is not None
            if ev_unfinished and not allow_unfinished_evidence:
                raise GateError(
                    f'entry[{entry_id}] 的 ground_truth_occlusion_control.evidence 包含未完成/待办占位文本（"{ev}"），'
                    '禁止以待办声明冒充已完成对照证据；请绑定可对账的对照条目 control_entry 或降级为 claim_type="engineering_preprocessing"'
                )
        require(bool(cid or ev),
                f'entry[{entry_id}] 的 ground_truth_occlusion_control 须至少提供 control_entry 或 evidence')
        return {'kind': kind, 'control_entry': cid, 'evidence': ev, 'evidence_unfinished': ev_unfinished}
    raise GateError(
        f'条目 {entry_id} 宣称数据增强/预处理创新（claim_type="augmentation_or_preprocessing"），'
        '必须配置 required_controls.ground_truth_occlusion_control（已知真值遮挡或模拟退化-还原对照），'
        '否则请降级为 claim_type="engineering_preprocessing"（常规工程预处理，严禁包装为核心算法创新）'
    )


def validate_entries_medai_metadata(entries: list[dict], reference: str, *,
                                    require_ablation_binding: bool = False,
                                    allow_unfinished_evidence: bool = False) -> list[dict]:
    """Validate optional MedAI claim/axis/ablation-control bindings on entries.

    Legacy configs omitting these fields pass untouched unless require_ablation_binding=True.
    Returns a structured audit summary list for entries with claims or role=='proposed'.
    """
    by_id = {e['id']: e for e in entries}
    audit_items: list[dict] = []

    for entry in entries:
        eid = entry['id']
        role = entry['role']

        axis_raw = entry.get('innovation_axis')
        axis_norm = normalize_single_innovation_axis(axis_raw, f'entry[{eid}].innovation_axis') if axis_raw is not None else None

        for text_key in ('claim', 'target_failure_mode', 'target_val_subgroup'):
            if entry.get(text_key) is not None:
                require(isinstance(entry[text_key], str) and entry[text_key].strip(),
                        f'entry[{eid}].{text_key} 若提供则必须为非空字符串')

        claim_type = entry.get('claim_type')
        if claim_type is not None:
            require(isinstance(claim_type, str) and claim_type in CLAIM_TYPES,
                    f'entry[{eid}].claim_type 必须属于 {CLAIM_TYPES}，收到: {claim_type}')
        elif require_ablation_binding and role == 'proposed':
            raise GateError(
                f'开启 require_ablation_binding 后，proposed 条目 {eid} 必须声明 claim_type '
                f'（可选：module / loss_or_training / augmentation_or_preprocessing / '
                f'engineering_preprocessing / clinical_validation）'
            )

        rc = entry.get('required_controls')
        if rc is not None:
            require(isinstance(rc, dict), f'entry[{eid}].required_controls 必须为对象')

        if claim_type is None or claim_type == 'none':
            continue

        bound_controls: list[dict] = []
        notes: list[str] = []
        downgraded = False
        has_reconcilable_gt_control = True
        unfinished_gt_evidence: str | None = None

        if claim_type == 'module':
            require(isinstance(rc, dict), f'模块创新条目 {eid} 必须提供 required_controls')
            abl = rc.get('ablation_entry')
            require(isinstance(abl, str) and abl.strip() and abl.strip() in by_id and abl.strip() != eid,
                    f'模块创新条目 {eid} 必须绑定有效的独立消融条目 required_controls.ablation_entry（且不能指向自身）')
            abl_id = abl.strip()
            abl_ref_rat = rc.get('ablation_is_reference_rationale')
            if abl_id == reference:
                require(
                    isinstance(abl_ref_rat, str) and abl_ref_rat.strip(),
                    f'模块创新条目 {eid} 的 required_controls.ablation_entry 默认禁止直接指向参照基线 {reference}；'
                    '请绑定独立去模块消融条目，或仅在单模块净增无混杂改动时显式提供非空 '
                    'required_controls.ablation_is_reference_rationale 说明基线为何可兼任独立消融对照',
                )
                require(
                    _UNFINISHED_EVIDENCE_RE.search(abl_ref_rat.strip()) is None,
                    f'模块创新条目 {eid} 的 required_controls.ablation_is_reference_rationale 包含未完成/待办占位文本'
                    f'（"{abl_ref_rat.strip()}"），请填写明确的单模块净增无混杂说明或绑定独立消融条目',
                )
                notes.append(f'基线兼任独立消融说明：{abl_ref_rat.strip()}')
            elif abl_ref_rat is not None:
                require(isinstance(abl_ref_rat, str) and abl_ref_rat.strip(),
                        f'模块创新条目 {eid} 的 ablation_is_reference_rationale 若提供则必须为非空字符串')
            bound_controls.append({'entry_id': abl_id, 'relation': 'module_ablation', 'required': True})

            sub_chk = rc.get('target_subgroup_degradation_check')
            target_sub = (entry.get('target_val_subgroup') or '').strip()
            has_sub_check = bool(target_sub) or (sub_chk is True) or (isinstance(sub_chk, str) and bool(sub_chk.strip()))
            require(
                has_sub_check,
                f'模块创新条目 {eid} 必须声明目标失效子群退化验证（设置 target_val_subgroup 或 '
                'required_controls.target_subgroup_degradation_check）',
            )
            mb_entry = rc.get('matched_budget_control_entry')
            mb_rat = rc.get('matched_budget_rationale')
            if mb_entry is not None:
                require(isinstance(mb_entry, str) and mb_entry.strip() and mb_entry.strip() in by_id and mb_entry.strip() != eid,
                        f'模块创新条目 {eid} 的 matched_budget_control_entry 无效: {mb_entry}')
                bound_controls.append({'entry_id': mb_entry.strip(), 'relation': 'matched_budget_control', 'required': True})
            elif isinstance(mb_rat, str) and mb_rat.strip():
                notes.append(f'等参量/同算力预算对照说明：{mb_rat.strip()}')
            else:
                notes.append('建议在可行时补充等参量/同算力预算对照（matched_budget_control_entry）或写明不可行理由（matched_budget_rationale）')

        elif claim_type == 'loss_or_training':
            require(isinstance(rc, dict), f'损失/训练范式创新条目 {eid} 必须提供 required_controls')
            sb = rc.get('same_backbone_control_entry')
            require(isinstance(sb, str) and sb.strip() and sb.strip() in by_id and sb.strip() != eid,
                    f'损失/训练范式创新条目 {eid} 必须绑定同骨干单变量对照条目 required_controls.same_backbone_control_entry')
            if 'same_backbone_confirmed' in rc:
                require(rc['same_backbone_confirmed'] is True,
                        f'损失/训练范式创新条目 {eid} 的 same_backbone_confirmed 不能为 False')
            bound_controls.append({'entry_id': sb.strip(), 'relation': 'same_backbone_control', 'required': True})

        elif claim_type == 'augmentation_or_preprocessing':
            require(
                isinstance(rc, dict) and 'ground_truth_occlusion_control' in rc,
                f'数据增强/预处理创新条目 {eid} 必须配置 required_controls.ground_truth_occlusion_control'
                '（已知真值遮挡或模拟退化-还原对照），否则请降级为 claim_type="engineering_preprocessing"',
            )
            gt_ctrl = _extract_ground_truth_occlusion_control(
                rc['ground_truth_occlusion_control'],
                eid,
                by_id,
                allow_unfinished_evidence=allow_unfinished_evidence,
            )
            if gt_ctrl['control_entry']:
                bound_controls.append({
                    'entry_id': gt_ctrl['control_entry'],
                    'relation': f'gt_occlusion_or_degradation_control ({gt_ctrl["kind"]})',
                    'required': True,
                })
                has_reconcilable_gt_control = True
            else:
                has_reconcilable_gt_control = False
            if gt_ctrl['evidence_unfinished']:
                unfinished_gt_evidence = gt_ctrl['evidence']
                notes.append(f'退化/遮挡对照证据为未完成待办文本：{gt_ctrl["evidence"]}')
            elif gt_ctrl['evidence']:
                notes.append(f'退化/遮挡对照证据：{gt_ctrl["evidence"]}')

        elif claim_type == 'engineering_preprocessing':
            require(
                axis_norm != 'method',
                f'条目 {eid} 已降级为常规工程预处理（engineering_preprocessing），严禁归属方法创新轴（method）',
            )
            downgraded = True
            notes.append('已降级为常规工程预处理（无已知真值遮挡/模拟退化-还原对照，禁止包装为核心算法创新）')

        elif claim_type == 'clinical_validation':
            if reference != eid and reference in by_id:
                bound_controls.append({'entry_id': reference, 'relation': 'clinical_reference_baseline', 'required': False})

        audit_items.append({
            'entry_id': eid,
            'role': role,
            'claim_type': claim_type,
            'innovation_axis': axis_norm,
            'downgraded': downgraded,
            'bound_controls': bound_controls,
            'has_reconcilable_gt_control': has_reconcilable_gt_control,
            'unfinished_gt_evidence': unfinished_gt_evidence,
            'notes': notes,
        })

    return audit_items


def _latest_route_bindings(routes: list[dict] | None) -> list[dict]:
    for rt in reversed(routes or []):
        cb = rt.get('change_bindings') or []
        if cb:
            return cb
    return []


def resolve_entry_axis_and_binding(
    entry: dict,
    all_entries: list[dict],
    latest_bindings: list[dict],
) -> tuple[dict | None, str | None]:
    """Resolve effective route change binding and single innovation axis for an entry.

    Enforces the method-axis ban consistently on the final resolved axis for
    engineering_preprocessing entries (preventing route-level method inheritance).
    """
    eid = entry['id']
    claim_type = entry.get('claim_type')
    binding_by_entry = {b['entry_id']: b for b in latest_bindings if b.get('entry_id')}
    proposed_entries = [e for e in all_entries if e.get('role') == 'proposed']

    rb = binding_by_entry.get(eid)
    explicit_binding = rb is not None
    if rb is None and len(latest_bindings) == 1 and not latest_bindings[0].get('entry_id'):
        if len(proposed_entries) == 1 and proposed_entries[0]['id'] == eid:
            rb = latest_bindings[0]
        elif (
            entry.get('role') == 'proposed'
            and claim_type != 'engineering_preprocessing'
            and len([e for e in proposed_entries if e.get('claim_type') != 'engineering_preprocessing']) == 1
        ):
            rb = latest_bindings[0]

    raw_entry_axis = entry.get('innovation_axis')
    entry_axis = normalize_single_innovation_axis(raw_entry_axis, f'entry[{eid}].innovation_axis') if raw_entry_axis else None
    route_axis = (
        normalize_single_innovation_axis(rb['innovation_axis'], f'route_binding[{eid}].innovation_axis')
        if rb and rb.get('innovation_axis') else None
    )

    if claim_type == 'engineering_preprocessing':
        if entry_axis == 'method':
            raise GateError(f'条目 {eid} 已降级为常规工程预处理（engineering_preprocessing），严禁归属方法创新轴（method）')
        if route_axis == 'method':
            if explicit_binding:
                raise GateError(
                    f'条目 {eid} 已降级为常规工程预处理（engineering_preprocessing），'
                    '严禁通过 revise 四元组显式绑定方法创新轴（method）'
                )
            if entry_axis is None:
                if len(proposed_entries) == 1 and proposed_entries[0]['id'] == eid:
                    raise GateError(
                        f'条目 {eid} 已降级为常规工程预处理（engineering_preprocessing），'
                        '严禁通过 revise 四元组继承方法创新轴（method）'
                    )
            route_axis = None
            rb = None

    final_axis = entry_axis or route_axis
    if claim_type == 'engineering_preprocessing' and final_axis == 'method':
        raise GateError(f'条目 {eid} 已降级为常规工程预处理（engineering_preprocessing），严禁解析为方法创新轴（method）')
    return rb, final_axis


def validate_revise_bindings_against_entries(entries: list[dict], bindings: list[dict]) -> None:
    """Reject revise bindings that assign method axis to any engineering_preprocessing entry."""
    if not bindings:
        return
    by_id = {e['id']: e for e in entries}
    for idx, b in enumerate(bindings):
        target_eid = b.get('entry_id')
        if target_eid is not None:
            require(target_eid in by_id, f'change_bindings[{idx}].entry_id 不在当前实验条目中: {target_eid}')
            if by_id[target_eid].get('claim_type') == 'engineering_preprocessing' and b.get('innovation_axis') == 'method':
                raise GateError(
                    f'change_bindings[{idx}] 违反降级边界：条目 {target_eid} 已降级为 engineering_preprocessing，'
                    '严禁通过 revise 四元组归属方法创新轴（method）'
                )
    for entry in entries:
        if entry.get('claim_type') == 'engineering_preprocessing':
            resolve_entry_axis_and_binding(entry, entries, bindings)


def check_ablation_runs_for_freeze(cfg: dict, valid_entries: dict, freeze_entry_ids: list[str], *,
                                   routes: list[dict] | None = None,
                                   enforce: bool | None = None) -> list[dict]:
    """Audit bound controls for entries in config; block freeze if required/reconciled controls are incomplete.

    enforce semantics:
      - None (default, used by study.freeze): block when cfg.medai_gates.require_ablation_binding is True.
      - True: always block on incomplete bindings.
      - False (audit-only, used by export / E1.5 brief): never raise for missing runs/reconciled controls;
        return the structured audit list with binding_complete=False so gaps can be reported.
    """
    gates = validate_medai_gates_config(cfg)
    strict_meta = bool(gates['require_ablation_binding'] or enforce is True)
    should_block = bool(gates['require_ablation_binding']) if enforce is None else bool(enforce)
    audit_only = (enforce is False)
    entries = cfg['entries']
    items = validate_entries_medai_metadata(
        entries,
        cfg['reference'],
        require_ablation_binding=strict_meta,
        allow_unfinished_evidence=audit_only,
    )
    latest_bindings = _latest_route_bindings(routes)
    by_id = {e['id']: e for e in entries}
    freeze_set = set(freeze_entry_ids)
    out = []
    for item in items:
        eid = item['entry_id']
        entry = by_id[eid]
        # Consistently enforce method-axis ban on the final resolved axis for downgraded entries.
        _, resolved_axis = resolve_entry_axis_and_binding(entry, entries, latest_bindings)
        missing_controls = []
        missing_reconciled_reasons: list[str] = []
        for ctrl in item['bound_controls']:
            cid = ctrl['entry_id']
            has_runs = bool((valid_entries.get(cid) or {}).get('run_ids'))
            if ctrl.get('required') and not has_runs:
                missing_controls.append(cid)

        if item.get('unfinished_gt_evidence'):
            missing_reconciled_reasons.append(
                f'ground_truth_occlusion_control.evidence 包含未完成/待办占位文本（"{item["unfinished_gt_evidence"]}"），'
                '禁止以待办声明冒充已完成对照证据；请绑定并跑完可对账的 control_entry，或显式降级为非 method 轴的 engineering_preprocessing'
            )
        if item['claim_type'] == 'augmentation_or_preprocessing' and not item.get('has_reconcilable_gt_control', True):
            missing_reconciled_reasons.append(
                '缺少与 state.valid_entries 对账的已完成已知真值遮挡或模拟退化-还原对照运行（仅文本 evidence 不可放行冻结；'
                '请绑定并跑完 control_entry，或显式降级为非 method 轴的 engineering_preprocessing）'
            )

        binding_complete = (not missing_controls) and (not missing_reconciled_reasons)
        enriched = {
            **item,
            'innovation_axis': resolved_axis,
            'missing_control_val_runs': missing_controls,
            'missing_reconciled_evidence': missing_reconciled_reasons,
            'binding_complete': binding_complete,
        }
        out.append(enriched)
        if should_block and eid in freeze_set and not binding_complete:
            parts = []
            if missing_controls:
                parts.append(f'绑定的必选对照条目尚无有效验证集运行：{", ".join(missing_controls)}')
            if missing_reconciled_reasons:
                parts.extend(missing_reconciled_reasons)
            raise GateError(
                f'消融宣称-对照强绑定阻断冻结：条目 {eid}（claim_type={item["claim_type"]}）'
                + '；'.join(parts)
            )
    return out


def validate_val_error_autopsy(
    path: Path,
    *,
    valid_run_ids: set[str] | None = None,
    known_test_ids: set[str] | None = None,
    baseline_run_ids: list[str] | None = None,
) -> dict:
    """Validate Step 1.5 val_error_autopsy.md (strictly validation-only, zero-touch on locked test set)."""
    p = safe_path(path)
    require(p.is_file(), f'Step 1.5 基线失效解剖文件不存在: {p}')
    text = p.read_text(encoding='utf-8-sig')
    require(text.strip(), f'Step 1.5 基线失效解剖文件为空: {p}')

    for tok in _AUTOPSY_PLACEHOLDERS:
        require(tok not in text, f'val_error_autopsy.md 包含未清理占位符: {tok}')

    stripped_lines = [_strip_md_inline(ln) for ln in text.splitlines()]
    stripped_text = '\n'.join(stripped_lines)

    # 1. Layer 1: Explicit data-split field MUST exist and match the closed canonical validation-only whitelist.
    split_fields, blocks = _parse_autopsy_blocks(text)
    require(
        bool(split_fields),
        'val_error_autopsy.md 缺少显式数据分集来源声明（须明确写出如 `数据分集：val` 或 `split: val`，且仅限纯验证集）',
    )
    for lineno, raw_val in split_fields:
        _validate_split_field_closed_whitelist(raw_val, lineno)

    # 2. Layer 2: Logical-paragraph + sentence default-deny zero-touch audit across all remaining blocks.
    _validate_body_test_occurrences(blocks)

    # 3. Reject any locked test_id citations and reconcile any cited run_ids against completed validation runs.
    cited_test_ids = set(_TEST_ID_TOKEN_RE.findall(stripped_text))
    if known_test_ids:
        for tid in sorted(known_test_ids):
            if tid and tid in stripped_text:
                cited_test_ids.add(tid)
    require(
        not cited_test_ids,
        f'val_error_autopsy.md 严禁引用锁定测试记录 ID: {", ".join(sorted(cited_test_ids))}',
    )

    if valid_run_ids is not None:
        cited_run_ids = sorted(set(_RUN_ID_TOKEN_RE.findall(stripped_text)))
        invalid_rids = [rid for rid in cited_run_ids if rid not in valid_run_ids]
        require(
            not invalid_rids,
            f'val_error_autopsy.md 引用的 run_id 未与已完成的验证集运行对账（缺失/未完成/非验证 run）: {", ".join(invalid_rids)}',
        )

    require(_AUTOPSY_VAL_RE.search(stripped_text), 'val_error_autopsy.md 须明确标注仅基于验证集（val / 验证集）')
    require(_AUTOPSY_FAILURE_RE.search(stripped_text), 'val_error_autopsy.md 须包含基线高发失效模式解剖（失效模式 / failure mode）')
    require(_AUTOPSY_SUBGROUP_RE.search(stripped_text), 'val_error_autopsy.md 须包含难例子群分析（难例子群 / 子群 / subgroup）')

    return {
        'path': str(p),
        'present': True,
        'valid': True,
        'sha256': sha256_file(p),
        'baseline_run_ids_reconciled': list(baseline_run_ids) if baseline_run_ids is not None else None,
    }


def validate_change_bindings(changes: list[dict] | None, *, required: bool = False) -> list[dict]:
    """Validate revise 4-tuple bindings: change -> target_failure_mode -> target_val_subgroup -> single innovation_axis."""
    if not changes:
        if required:
            raise GateError(
                '开启 MedAI 路线修订绑定后，revise 必须至少记录 1 条四元组映射'
                '（改动项 change → 针对的基线失效模式 target_failure_mode → '
                '目标受益验证子集 target_val_subgroup → 所属单一创新轴 innovation_axis）；'
                '请通过 --changes-json 或 --change-item/--target-failure-mode/--target-val-subgroup/--innovation-axis 提供'
            )
        return []
    require(isinstance(changes, list), 'change_bindings 必须为对象列表')
    normalized: list[dict] = []
    for idx, item in enumerate(changes):
        require(isinstance(item, dict), f'change_bindings[{idx}] 必须为对象')
        change = item.get('change')
        failure_mode = item.get('target_failure_mode')
        subgroup = item.get('target_val_subgroup')
        require(isinstance(change, str) and change.strip(), f'change_bindings[{idx}] 缺少非空字段 change（改动项）')
        require(isinstance(failure_mode, str) and failure_mode.strip(),
                f'change_bindings[{idx}] 缺少非空字段 target_failure_mode（针对的基线失效模式）')
        require(isinstance(subgroup, str) and subgroup.strip(),
                f'change_bindings[{idx}] 缺少非空字段 target_val_subgroup（目标受益验证子集）')
        axis = normalize_single_innovation_axis(item.get('innovation_axis'), f'change_bindings[{idx}].innovation_axis')
        rec = {
            'change': change.strip(),
            'target_failure_mode': failure_mode.strip(),
            'target_val_subgroup': subgroup.strip(),
            'innovation_axis': axis,
        }
        if item.get('entry_id') is not None:
            require(isinstance(item['entry_id'], str) and item['entry_id'].strip(),
                    f'change_bindings[{idx}].entry_id 必须为非空字符串')
            rec['entry_id'] = item['entry_id'].strip()
        normalized.append(rec)
    return normalized


def extract_subgroup_metrics(res: dict, primary_metric_name: str) -> dict[str, dict[str, float]]:
    """Extract optional subgroup_metrics from result.json (100% optional, validates finite numbers when present)."""
    raw = res.get('subgroup_metrics')
    if raw is None:
        return {}
    require(isinstance(raw, dict), 'result.json 的 subgroup_metrics 必须为对象')
    out: dict[str, dict[str, float]] = {}
    for sub_name, sub_val in raw.items():
        require(isinstance(sub_name, str) and sub_name.strip(), 'subgroup_metrics 的子群名必须为非空字符串')
        sname = sub_name.strip()
        if isinstance(sub_val, (int, float)) and not isinstance(sub_val, bool):
            out[sname] = {primary_metric_name: number(sub_val, f'subgroup_metrics.{sname}')}
        elif isinstance(sub_val, dict):
            parsed: dict[str, float] = {}
            for k, v in sub_val.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    parsed[str(k)] = number(v, f'subgroup_metrics.{sname}.{k}')
            if parsed:
                out[sname] = parsed
        else:
            raise GateError(f'subgroup_metrics.{sname} 必须为数值或指标字典')
    return out


def summarize_subgroup_runs(ordered_runs: list[dict], primary_metric_name: str, higher: bool) -> dict[str, dict]:
    """Aggregate optional subgroup_metrics across seeds."""
    sub_names = sorted({
        sname
        for r in ordered_runs
        for sname in (r.get('subgroup_metrics') or {}).keys()
    })
    out: dict[str, dict] = {}
    for sname in sub_names:
        metric_keys = sorted({
            mk
            for r in ordered_runs
            for mk in ((r.get('subgroup_metrics') or {}).get(sname) or {}).keys()
        })
        m_summary: dict[str, dict] = {}
        for mk in metric_keys:
            vals = [
                float(r['subgroup_metrics'][sname][mk])
                for r in ordered_runs
                if mk in ((r.get('subgroup_metrics') or {}).get(sname) or {})
            ]
            if vals:
                m_summary[mk] = {
                    'n_seeds': len(vals),
                    'mean': stats.aggregate(vals, 'mean', higher if mk == primary_metric_name else True),
                    'sd': stats.seed_sd(vals),
                }
        if m_summary:
            out[sname] = m_summary
    return out


def _subgroup_mean_for_entry(entry_summary: dict | None, subgroup: str | None, pm_name: str) -> tuple[float | None, float | None]:
    """Strictly extract the exact same-named primary metric for subgroup (NEVER fall back to another metric name)."""
    if not entry_summary or not subgroup:
        return None, None
    subs = entry_summary.get('subgroups') or {}
    sub_info = subs.get(subgroup)
    if isinstance(sub_info, dict):
        pm_info = sub_info.get(pm_name)
        if isinstance(pm_info, dict) and pm_info.get('mean') is not None:
            return float(pm_info['mean']), float(pm_info.get('sd', 0.0))
    return None, None


def _subgroup_other_metrics(entry_summary: dict | None, subgroup: str | None, pm_name: str) -> dict[str, float]:
    """Return non-primary subgroup metrics under their true metric names (never mislabeled as pm_name)."""
    if not entry_summary or not subgroup:
        return {}
    subs = entry_summary.get('subgroups') or {}
    sub_info = subs.get(subgroup)
    if not isinstance(sub_info, dict):
        return {}
    out: dict[str, float] = {}
    for mk, mv in sorted(sub_info.items()):
        if mk == pm_name or mk == 'n_cases':
            continue
        if isinstance(mv, dict) and mv.get('mean') is not None:
            out[mk] = round(float(mv['mean']), 6)
    return out


def _completed_test_summary_by_entry(state: dict) -> dict[str, dict]:
    frozen = state.get('frozen') or {}
    freeze_id = frozen.get('freeze_id')
    route_rev = state.get('route_revision')
    out: dict[str, dict] = {}
    for t in state.get('tests', []):
        st = t.get('status') or ('completed' if not t.get('error') else 'failed')
        if st not in ('completed', 'passed') or t.get('error') or not t.get('summary'):
            continue
        if freeze_id and t.get('freeze_id') and t.get('freeze_id') != freeze_id:
            continue
        if not freeze_id and t.get('route_revision') != route_rev:
            continue
        out[t['entry']] = t
    return out


def build_contribution_evidence_map(
    cfg: dict,
    state: dict,
    routes: list[dict],
    *,
    include_locked_test: bool = True,
) -> list[dict]:
    """Build structured Contribution-to-Evidence Map linking claims, run_ids, controls, and overall/subgroup deltas."""
    pm_name = cfg['primary_metric']['name']
    pm_dir = cfg['primary_metric']['direction']
    ref_id = cfg['reference']
    valid = state.get('valid_entries') or {}
    tests_by_entry = _completed_test_summary_by_entry(state) if include_locked_test else {}
    latest_bindings = _latest_route_bindings(routes)
    all_entries = cfg['entries']

    # Include proposed entries + any entry explicitly declaring claim or claim_type.
    target_entries = [
        e for e in all_entries
        if e.get('role') == 'proposed' or e.get('claim') or (e.get('claim_type') not in (None, 'none'))
    ]

    result: list[dict] = []
    for entry in target_entries:
        eid = entry['id']
        rb, axis_norm = resolve_entry_axis_and_binding(entry, all_entries, latest_bindings)
        claim_text = (entry.get('claim') or (rb['change'] if rb else None) or entry['description']).strip()
        claim_type = entry.get('claim_type')
        failure_mode = entry.get('target_failure_mode') or (rb['target_failure_mode'] if rb else None)
        target_sub = entry.get('target_val_subgroup') or (rb['target_val_subgroup'] if rb else None)
        rc = entry.get('required_controls') or {}
        if not target_sub and isinstance(rc.get('target_subgroup_degradation_check'), str):
            target_sub = rc['target_subgroup_degradation_check'].strip()

        # Collect control entries (always preserve distinct (entry_id, relation) pairs so an authorized
        # reference-as-ablation retains BOTH reference_baseline and module_ablation relations).
        controls_spec: list[tuple[str, str]] = []
        seen_ctrl_pairs: set[tuple[str, str]] = set()
        if ref_id and ref_id != eid:
            controls_spec.append((ref_id, 'reference_baseline'))
            seen_ctrl_pairs.add((ref_id, 'reference_baseline'))
        for key, rel in (
            ('ablation_entry', 'module_ablation'),
            ('matched_budget_control_entry', 'matched_budget_control'),
            ('same_backbone_control_entry', 'same_backbone_control'),
        ):
            cid = rc.get(key)
            if isinstance(cid, str) and cid.strip() and cid.strip() != eid:
                pair = (cid.strip(), rel)
                if pair not in seen_ctrl_pairs:
                    controls_spec.append(pair)
                    seen_ctrl_pairs.add(pair)
        gt_raw = rc.get('ground_truth_occlusion_control')
        gt_cid = gt_raw.strip() if isinstance(gt_raw, str) else (gt_raw.get('control_entry') if isinstance(gt_raw, dict) else None)
        if isinstance(gt_cid, str) and gt_cid.strip() and gt_cid.strip() != eid:
            pair = (gt_cid.strip(), 'gt_occlusion_or_degradation_control')
            if pair not in seen_ctrl_pairs:
                controls_spec.append(pair)
                seen_ctrl_pairs.add(pair)

        abl_ref_rat = rc.get('ablation_is_reference_rationale')
        abl_ref_note = (
            abl_ref_rat.strip()
            if isinstance(abl_ref_rat, str) and abl_ref_rat.strip() and rc.get('ablation_entry') == ref_id
            else None
        )

        def _put_control_delta(target: dict[str, dict], cid: str, rel: str, c_mean: float, delta: float) -> None:
            rec_obj: dict = {
                'entry_id': cid,
                'relation': rel,
                'control_mean': round(c_mean, 6),
                'delta': round(delta, 6),
            }
            if rel == 'module_ablation' and abl_ref_note:
                rec_obj['rationale'] = abl_ref_note
            if cid not in target:
                target[cid] = {
                    'relation': rel,
                    'control_mean': rec_obj['control_mean'],
                    'delta': rec_obj['delta'],
                }
                if rel == 'module_ablation' and abl_ref_note:
                    target[cid]['rationale'] = abl_ref_note
            else:
                existing = target[cid]
                rels = list(existing.get('relations') or [existing['relation']])
                if rel not in rels:
                    rels.append(rel)
                existing['relations'] = rels
                target[f'{cid}:{rel}'] = rec_obj

        e_val = valid.get(eid)
        e_runs = list((e_val or {}).get('run_ids') or [])
        ctrl_records = []
        missing_ctrl_runs = []
        for cid, rel in controls_spec:
            c_runs = list((valid.get(cid) or {}).get('run_ids') or [])
            c_rec: dict = {'entry_id': cid, 'relation': rel, 'run_ids': c_runs}
            if rel == 'module_ablation' and abl_ref_note:
                c_rec['rationale'] = abl_ref_note
            ctrl_records.append(c_rec)
            if not c_runs and cid not in missing_ctrl_runs:
                missing_ctrl_runs.append(cid)

        # Overall validation metric deltas
        base_val = valid.get(ref_id) if ref_id != eid else None
        overall_controls: dict[str, dict] = {}
        for cid, rel in controls_spec:
            c_val = valid.get(cid)
            if e_val and c_val:
                _put_control_delta(
                    overall_controls, cid, rel, float(c_val['mean']), float(e_val['mean']) - float(c_val['mean']),
                )
        overall_val = {
            'metric': pm_name,
            'direction': pm_dir,
            'entry_mean': round(float(e_val['mean']), 6) if e_val else None,
            'entry_sd': round(float(e_val['sd']), 6) if e_val and e_val.get('n_seeds', 0) >= 2 else None,
            'baseline_mean': round(float(base_val['mean']), 6) if base_val else None,
            'delta_vs_baseline': (
                round(float(e_val['mean']) - float(base_val['mean']), 6)
                if e_val and base_val else None
            ),
            'controls': overall_controls,
        }

        # Target failure subgroup validation metric deltas (STRICT same-named metric comparison ONLY)
        sub_val_summary = None
        missing_val_sub_comparators: list[str] = []
        if target_sub:
            e_sm, e_ssd = _subgroup_mean_for_entry(e_val, target_sub, pm_name)
            e_other = _subgroup_other_metrics(e_val, target_sub, pm_name)
            if e_sm is None:
                detail = f'missing {pm_name}; reported: {", ".join(sorted(e_other))}' if e_other else f'missing {pm_name}'
                missing_val_sub_comparators.append(f'{eid} ({detail})')

            b_sm, _ = _subgroup_mean_for_entry(base_val, target_sub, pm_name)
            sub_controls: dict[str, dict] = {}
            sub_control_other: dict[str, dict[str, float]] = {}
            seen_missing_sub_cids: set[str] = set()
            for cid, rel in controls_spec:
                c_val = valid.get(cid)
                c_sm, _ = _subgroup_mean_for_entry(c_val, target_sub, pm_name)
                c_other = _subgroup_other_metrics(c_val, target_sub, pm_name)
                if c_other:
                    sub_control_other[cid] = c_other
                if c_sm is None:
                    if cid not in seen_missing_sub_cids:
                        detail = f'missing {pm_name}; reported: {", ".join(sorted(c_other))}' if c_other else f'missing {pm_name}'
                        missing_val_sub_comparators.append(f'{cid} ({detail})')
                        seen_missing_sub_cids.add(cid)
                elif e_sm is not None:
                    _put_control_delta(sub_controls, cid, rel, c_sm, e_sm - c_sm)
            sub_val_summary = {
                'subgroup': target_sub,
                'metric': pm_name,
                'entry_mean': round(e_sm, 6) if e_sm is not None else None,
                'entry_sd': round(e_ssd, 6) if e_sm is not None and e_ssd is not None else None,
                'baseline_mean': round(b_sm, 6) if b_sm is not None else None,
                'delta_vs_baseline': round(e_sm - b_sm, 6) if e_sm is not None and b_sm is not None else None,
                'controls': sub_controls,
                'entry_other_metrics': e_other,
                'control_other_metrics': sub_control_other,
                'missing_comparators': missing_val_sub_comparators,
                'subgroup_evidence_complete': not missing_val_sub_comparators,
            }

        # Optional locked test metrics (strictly omitted when include_locked_test=False)
        locked_test = None
        missing_test_sub_comparators: list[str] = []
        if include_locked_test:
            t_rec = tests_by_entry.get(eid)
            if t_rec and t_rec.get('summary'):
                t_sum = t_rec['summary']
                b_trec = tests_by_entry.get(ref_id) if ref_id != eid else None
                b_tsum = b_trec['summary'] if b_trec and b_trec.get('summary') else None
                t_sub_mean, _ = _subgroup_mean_for_entry(t_sum, target_sub, pm_name) if target_sub else (None, None)
                t_sub_other = _subgroup_other_metrics(t_sum, target_sub, pm_name) if target_sub else {}
                b_tsub_mean, _ = _subgroup_mean_for_entry(b_tsum, target_sub, pm_name) if target_sub else (None, None)
                t_sub_controls: dict[str, dict] = {}
                t_overall_controls: dict[str, dict] = {}

                if target_sub and t_sub_mean is None:
                    detail = f'missing {pm_name}; reported: {", ".join(sorted(t_sub_other))}' if t_sub_other else f'missing {pm_name}'
                    missing_test_sub_comparators.append(f'{eid} ({detail})')

                seen_missing_test_cids: set[str] = set()
                for cid, rel in controls_spec:
                    c_trec = tests_by_entry.get(cid)
                    c_tsum = c_trec['summary'] if c_trec and c_trec.get('summary') else None
                    if c_tsum is not None:
                        _put_control_delta(
                            t_overall_controls, cid, rel, float(c_tsum['mean']), float(t_sum['mean']) - float(c_tsum['mean']),
                        )
                    if target_sub:
                        c_tsub_mean, _ = _subgroup_mean_for_entry(c_tsum, target_sub, pm_name)
                        c_tsub_other = _subgroup_other_metrics(c_tsum, target_sub, pm_name)
                        if c_tsub_mean is None:
                            if cid not in seen_missing_test_cids:
                                if c_tsum is None:
                                    missing_test_sub_comparators.append(f'{cid} (missing locked test)')
                                else:
                                    detail = f'missing {pm_name}; reported: {", ".join(sorted(c_tsub_other))}' if c_tsub_other else f'missing {pm_name}'
                                    missing_test_sub_comparators.append(f'{cid} ({detail})')
                                seen_missing_test_cids.add(cid)
                        elif t_sub_mean is not None:
                            _put_control_delta(t_sub_controls, cid, rel, c_tsub_mean, t_sub_mean - c_tsub_mean)

                locked_test = {
                    'test_id': t_rec['test_id'],
                    'metric': pm_name,
                    'entry_mean': round(float(t_sum['mean']), 6),
                    'entry_sd': round(float(t_sum['sd']), 6) if t_sum.get('n_seeds', 0) >= 2 else None,
                    'baseline_mean': round(float(b_tsum['mean']), 6) if b_tsum else None,
                    'delta_vs_baseline': (
                        round(float(t_sum['mean']) - float(b_tsum['mean']), 6) if b_tsum else None
                    ),
                    'controls': t_overall_controls,
                    'target_subgroup': target_sub,
                    'target_subgroup_mean': round(t_sub_mean, 6) if t_sub_mean is not None else None,
                    'target_subgroup_baseline_mean': round(b_tsub_mean, 6) if b_tsub_mean is not None else None,
                    'target_subgroup_delta_vs_baseline': (
                        round(t_sub_mean - b_tsub_mean, 6) if t_sub_mean is not None and b_tsub_mean is not None else None
                    ),
                    'target_subgroup_controls': t_sub_controls,
                    'target_subgroup_other_metrics': t_sub_other,
                    'missing_subgroup_comparators': missing_test_sub_comparators,
                    'subgroup_evidence_complete': (not target_sub) or (not missing_test_sub_comparators),
                }

        gt_ev = gt_raw.get('evidence') if isinstance(gt_raw, dict) else None
        gt_ev_unfinished = isinstance(gt_ev, str) and bool(_UNFINISHED_EVIDENCE_RE.search(gt_ev))
        downgraded_note = None
        if claim_type == 'engineering_preprocessing':
            downgraded_note = '已降级为常规工程预处理（无真值遮挡/模拟退化-还原对照，严禁包装为核心算法创新）'
            ev_status = 'downgraded_engineering'
        elif not e_runs:
            ev_status = 'pending_runs'
        elif missing_ctrl_runs:
            ev_status = 'incomplete_missing_control_runs'
        elif claim_type == 'augmentation_or_preprocessing' and (not (isinstance(gt_cid, str) and gt_cid.strip()) or gt_ev_unfinished):
            ev_status = 'incomplete_missing_reconciled_gt_control'
        elif target_sub and missing_val_sub_comparators:
            ev_status = 'incomplete_missing_subgroup_metrics'
        elif include_locked_test and locked_test is not None and target_sub and missing_test_sub_comparators:
            ev_status = 'incomplete_missing_test_subgroup_metrics'
        else:
            ev_status = 'complete'

        row_item = {
            'entry_id': eid,
            'role': entry['role'],
            'claim': claim_text,
            'claim_type': claim_type,
            'downgraded_note': downgraded_note,
            'innovation_axis': axis_norm,
            'target_failure_mode': failure_mode,
            'target_val_subgroup': target_sub,
            'run_ids': e_runs,
            'control_entries': ctrl_records,
            'overall_val_metric': overall_val,
            'target_subgroup_val_metric': sub_val_summary,
            'missing_subgroup_comparators': missing_val_sub_comparators,
            'evidence_status': ev_status,
        }
        if include_locked_test:
            row_item['locked_test_metric'] = locked_test
        result.append(row_item)

    return result


def _fmt_delta(val: float | None, mean: float | None, base: float | None) -> str:
    if mean is None:
        return '缺失同名主指标'
    if val is None or base is None:
        return f'{mean:.4g}'
    sign = '+' if val >= 0 else ''
    return f'{mean:.4g} (vs {base:.4g}, Δ={sign}{val:.4g})'


def render_contribution_evidence_markdown(contrib_map: list[dict], pm_name: str, *,
                                          include_locked_test: bool = True) -> list[str]:
    if not contrib_map:
        return ['暂无声明为 proposed 或显式贡献宣称的条目。']
    header = (
        f'| 核心贡献宣称（条目 / 单一轴 / 类型） | 对应 Run IDs | 对照条目与 Run IDs | '
        f'验证集总体 {pm_name} 变化 | 目标失效子集 {pm_name} 变化 | '
        + (f'锁定测试集 {pm_name} 变化 | ' if include_locked_test else '')
        + '闭环状态 |'
    )
    sep = '|---|---|---|---|---|' + ('---|' if include_locked_test else '') + '---|'
    lines = [header, sep]
    for item in contrib_map:
        meta_parts = [f'`{item["entry_id"]}`']
        if item.get('innovation_axis'):
            meta_parts.append(axis_display_label(item['innovation_axis']))
        if item.get('claim_type'):
            meta_parts.append(item['claim_type'])
        claim_cell = f'{item["claim"]}（{" / ".join(meta_parts)}）'
        if item.get('downgraded_note'):
            claim_cell += f'【{item["downgraded_note"]}】'
        run_cell = ', '.join(f'`{r}`' for r in item['run_ids']) or '—'
        ctrl_parts = []
        for c in item['control_entries']:
            c_runs = ', '.join(f'`{r}`' for r in c['run_ids']) or '待运行'
            part = f'`{c["entry_id"]}`({c["relation"]}): {c_runs}'
            if c.get('rationale'):
                part += f' [说明: {c["rationale"]}]'
            ctrl_parts.append(part)
        ctrl_cell = '; '.join(ctrl_parts) or '—'

        ov = item['overall_val_metric']
        ov_cell = (
            '待运行' if ov.get('entry_mean') is None
            else _fmt_delta(ov.get('delta_vs_baseline'), ov.get('entry_mean'), ov.get('baseline_mean'))
        )
        extra_ov = [
            f'vs `{d.get("entry_id", cid)}`({d["relation"]}) Δ={("+" if d["delta"] >= 0 else "")}{d["delta"]:.4g}'
            if ':' in cid else f'vs `{cid}` Δ={("+" if d["delta"] >= 0 else "")}{d["delta"]:.4g}'
            for cid, d in (ov.get('controls') or {}).items()
            if d.get('relation') != 'reference_baseline'
        ]
        if extra_ov:
            ov_cell += '; ' + '; '.join(extra_ov)

        sv = item.get('target_subgroup_val_metric')
        if sv:
            sub_cell = f'`{sv["subgroup"]}`: ' + _fmt_delta(
                sv.get('delta_vs_baseline'), sv.get('entry_mean'), sv.get('baseline_mean'),
            )
            extra_sub = [
                f'vs `{d.get("entry_id", cid)}`({d["relation"]}) Δ={("+" if d["delta"] >= 0 else "")}{d["delta"]:.4g}'
                if ':' in cid else f'vs `{cid}` Δ={("+" if d["delta"] >= 0 else "")}{d["delta"]:.4g}'
                for cid, d in (sv.get('controls') or {}).items()
                if d.get('relation') != 'reference_baseline'
            ]
            if extra_sub:
                sub_cell += '; ' + '; '.join(extra_sub)
            if sv.get('entry_other_metrics'):
                other_s = ', '.join(f'{k}={v:.4g}' for k, v in sv['entry_other_metrics'].items())
                sub_cell += f' [非主指标: {other_s}]'
            if sv.get('missing_comparators'):
                sub_cell += f'（缺证: {"; ".join(sv["missing_comparators"])}）'
        else:
            sub_cell = '—'

        row = f'| {claim_cell} | {run_cell} | {ctrl_cell} | {ov_cell} | {sub_cell} | '
        if include_locked_test:
            lt = item.get('locked_test_metric')
            if lt:
                lt_cell = _fmt_delta(lt.get('delta_vs_baseline'), lt.get('entry_mean'), lt.get('baseline_mean'))
                if lt.get('target_subgroup'):
                    if lt.get('target_subgroup_mean') is not None:
                        lt_cell += f'; `{lt["target_subgroup"]}`: ' + _fmt_delta(
                            lt.get('target_subgroup_delta_vs_baseline'),
                            lt.get('target_subgroup_mean'),
                            lt.get('target_subgroup_baseline_mean'),
                        )
                    else:
                        lt_cell += f'; `{lt["target_subgroup"]}`: 缺失同名主指标'
                    if lt.get('target_subgroup_other_metrics'):
                        other_ts = ', '.join(f'{k}={v:.4g}' for k, v in lt['target_subgroup_other_metrics'].items())
                        lt_cell += f' [非主指标: {other_ts}]'
                    if lt.get('missing_subgroup_comparators'):
                        lt_cell += f'（缺证: {"; ".join(lt["missing_subgroup_comparators"])}）'
            else:
                lt_cell = '尚未测试'
            row += f'{lt_cell} | '
        row += f'`{item["evidence_status"]}` |'
        lines.append(row)
    return lines


def build_e15_prefreeze_brief(root: Path, cfg: dict, state: dict, routes: list[dict],
                              contrib_map: list[dict], ablation_audit: list[dict]) -> dict:
    """Build strictly validation-only E1.5 pre-freeze review brief (ZERO locked test metrics)."""
    autopsy_path = safe_path(root) / 'val_error_autopsy.md'
    autopsy_info = {
        'path': str(autopsy_path),
        'present': autopsy_path.is_file(),
        'sha256': sha256_file(autopsy_path) if autopsy_path.is_file() else None,
    }
    val_only_contrib = []
    for item in contrib_map:
        cleaned = copy.deepcopy(item)
        cleaned.pop('locked_test_metric', None)
        val_only_contrib.append(cleaned)

    hints: list[str] = []
    if not autopsy_info['present']:
        hints.append('缺少 Step 1.5 验证集基线失效解剖 `val_error_autopsy.md`（请仅基于验证集补齐，严禁触碰测试集）')
    for a in ablation_audit:
        if a.get('missing_control_val_runs'):
            hints.append(
                f'条目 `{a["entry_id"]}`（{a["claim_type"]}）缺少已完成的必选对照验证集运行：{", ".join(a["missing_control_val_runs"])}'
            )
        for reason in a.get('missing_reconciled_evidence') or []:
            hints.append(f'条目 `{a["entry_id"]}`：{reason}')
        for note in a.get('notes') or []:
            if '建议' in note:
                hints.append(f'条目 `{a["entry_id"]}`：{note}')
    for item in val_only_contrib:
        if item['evidence_status'] == 'incomplete_missing_subgroup_metrics':
            miss = '; '.join(item.get('missing_subgroup_comparators') or [])
            hints.append(
                f'条目 `{item["entry_id"]}` 目标失效子群 `{item["target_val_subgroup"]}` 存在同名主指标缺证（{miss}）'
            )

    val_only_entries = {}
    for eid, info in (state.get('valid_entries') or {}).items():
        val_only_entries[eid] = {
            'n_seeds': info.get('n_seeds'),
            'run_ids': list(info.get('run_ids') or []),
            'mean': info.get('mean'),
            'sd': info.get('sd'),
            'subgroups': info.get('subgroups') or {},
            'route_revision': info.get('route_revision'),
        }

    return {
        'hook': 'Editorial-QA E1.5',
        'parallel_with': 'Reviewer-QA T2 (read-only snapshot)',
        'pretest_check_sequence': 'MedAI-Lead records stateful pretest-check after Reviewer-QA T2 PASS, then submits T2 + E1.5 together for Owner freeze',
        'zero_touch_locked_test': True,
        'locked_test_untouched_in_state': int(state.get('test_looks', 0)) == 0 and len(state.get('tests') or []) == 0,
        'study_id': cfg['study_id'],
        'route_revision': state['route_revision'],
        'primary_metric': cfg['primary_metric'],
        'medai_gates': validate_medai_gates_config(cfg),
        'plan_path': cfg['plan_path'],
        'val_error_autopsy': autopsy_info,
        'routes_count': len(routes),
        'validation_entries': val_only_entries,
        'ablation_binding_audit': ablation_audit,
        'validation_contribution_map': val_only_contrib,
        'missing_evidence_hints': hints,
        'e15_recorded_on_freeze': (state.get('frozen') or {}).get('e15_check'),
    }


def render_e15_prefreeze_markdown(brief: dict) -> list[str]:
    pm_name = brief['primary_metric']['name']
    autopsy = brief['val_error_autopsy']
    lines = [
        f'- **审查钩子**：`{brief["hook"]}`（与 `{brief["parallel_with"]}` 并行运行，**100% 零触碰锁定测试集**；待 `Reviewer-QA` 签发 T2 PASS 后由 `MedAI-Lead` 登记有状态 `controller.py pretest-check`，再将 T2 与 E1.5 结论一并呈报老板拍板 `controller.py freeze`）',
        f'- **锁定测试集未触碰核验**：`{"PASS (test_looks=0)" if brief["locked_test_untouched_in_state"] else "已存在测试记录（本简报仍严格屏蔽全部测试集指标）"}`',
        f'- **输入锚点**：计划书对标卡 `{brief["plan_path"]}` ｜ Step 1.5 验证集失效解剖 `{"已存在 (" + str(autopsy["sha256"])[:12] + ")" if autopsy["present"] else "未发现 val_error_autopsy.md"}`',
        '- **筛查目标**：仅基于验证集独立简报（`export --e15-brief`）、`val_error_autopsy.md` 与计划书高一档期刊 4 列对标卡，筛查不可逆 `freeze` 前最缺的 1–2 组对照或子群实验，在 `MedAI-Lead` 据 T2 签审凭据登记 `pretest-check` 后，与技术 `T2` 结论一并呈交老板拍板 `freeze`。',
        '',
        '### 验证集贡献-证据映射（供 E1.5 预检，不含测试集分数）',
        '',
        *render_contribution_evidence_markdown(brief['validation_contribution_map'], pm_name, include_locked_test=False),
        '',
        '### E1.5 自动核对提示（待补对照/子群线索）',
        '',
    ]
    if brief['missing_evidence_hints']:
        for h in brief['missing_evidence_hints']:
            lines.append(f'- {h}')
    else:
        lines.append('- 当前声明条目在验证集侧的失效解剖、绑定对照运行与目标子群指标均已就绪，可进入 E1.5 期刊对标审稿完备度评估。')
    if brief.get('e15_recorded_on_freeze'):
        rec = brief['e15_recorded_on_freeze']
        lines += [
            '',
            f'- **已登记 E1.5 回执**：message_id=`{rec.get("message_id")}` ｜ 摘要：{rec.get("summary")}',
        ]
    return lines
