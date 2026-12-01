"""Scoped organization suggestions, independent of memory recall or ranking.

A dismissal is a small acknowledgement of one exact topic/member set. It is
not a memory lifecycle, recall policy, or permanent topic mute.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata


DISMISSALS_SCHEMA = '''CREATE TABLE IF NOT EXISTS memory_hint_dismissals (
 owner_id TEXT NOT NULL, model_id TEXT NOT NULL, hint_id TEXT NOT NULL,
 dismissed_at TEXT NOT NULL, PRIMARY KEY(owner_id,model_id,hint_id))'''


def normalize_topic(topic):
    return unicodedata.normalize('NFKC', topic).strip().casefold()


def bare_ref(ref):
    from .memory_consolidation import identity
    module, item_id = identity(ref)
    return f'{module}://{item_id}'


def make_hint(*, owner_id, model_id, kind, topic, refs):
    """Pure stable signature: revisions, input order and duplicate refs do not count."""
    if kind not in {'merge', 'relation'}:
        raise ValueError('invalid_memory_hint_kind')
    topic = normalize_topic(topic)
    if not topic:
        raise ValueError('invalid_memory_hint_topic')
    refs = sorted({bare_ref(ref) for ref in refs})
    payload = json.dumps([1, owner_id, model_id, kind, topic, refs],
                         ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return {'hint_id': 'mh1_' + hashlib.sha256(payload).hexdigest(),
            'kind': kind, 'topic': topic,
            'modules': sorted({ref.split('://', 1)[0] for ref in refs}),
            'refs': refs,
            'action': 'merge_memories' if kind == 'merge' else 'attach_memory_relation'}


def validate_hint_id(hint_id):
    if not isinstance(hint_id, str) or not re.fullmatch(r'mh1_[0-9a-f]{64}', hint_id):
        raise ValueError('invalid_memory_hint_id')


def is_dismissed(db, *, owner_id, model_id, hint_id):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_hint_dismissals'").fetchone()
    return bool(exists and db.execute(
        'SELECT 1 FROM memory_hint_dismissals WHERE owner_id=? AND model_id=? AND hint_id=?',
        (owner_id, model_id, hint_id)).fetchone())


def keyword_hints(db, *, owner_id, model_id, query=None, enabled=None,
                  match_query=True, include_dismissed=False, actionable_only=True):
    """Build full active topic sets, then gate whole suggestions for this context.

    Filtering a member out must not silently mint an alternative dismissal ID.
    Same-brain groups gate independently; a disabled other brain only blocks
    the cross-brain suggestion. This conservative rule never reveals hidden
    members through a new hint. No database writes occur here.
    """
    from .memory_consolidation import MODULES, TABLES, MemoryConsolidationStore
    from .force_recall import _target, _blocked, _projection, literal_position
    groups, eligible, current_refs = {}, {}, {}
    scope = owner_id, model_id
    for module, (table, key, _) in TABLES.items():
        if not MemoryConsolidationStore._exists(db, table):
            continue
        for row in db.execute(f'SELECT {key} FROM {table} WHERE owner_id=? AND model_id=?', scope):
            item = _target(db, scope, module, row[0])
            blocked = _blocked(module, item)
            if blocked in {'memory_unavailable', 'memory_inactive', 'plan_not_active_or_paused', 'tool_card_expired'}:
                continue
            ref = f'{module}://{row[0]}'
            # The signature uses stable identities, while the tool-facing view
            # carries the version actually read here. Never invent @1 or drop
            # the relation writer's explicit stale-version protection.
            current_refs[ref] = item['item_ref']
            eligible[ref] = (not _blocked(module, item, query)
                             and _projection(module, item).get('presentation') != 'neutral_hint'
                             and (enabled is None or enabled(MODULES[module])))
            for word in item.get('keywords', []):
                topic = normalize_topic(word)
                if topic and (query is None or not match_query or literal_position(query, [topic]) >= 0):
                    groups.setdefault(topic, {}).setdefault(module, set()).add(ref)
    hints = []
    for topic, brains in sorted(groups.items()):
        candidates = [('merge', refs) for _, refs in sorted(brains.items()) if len(refs) >= 3]
        if len(brains) >= 2:
            candidates.append(('relation', set().union(*brains.values())))
        for kind, refs in candidates:
            if actionable_only and not all(eligible[ref] for ref in refs):
                continue
            hint = make_hint(owner_id=owner_id, model_id=model_id, kind=kind, topic=topic, refs=refs)
            if include_dismissed or not is_dismissed(db, owner_id=owner_id, model_id=model_id, hint_id=hint['hint_id']):
                hint['refs'] = [current_refs[ref] for ref in hint['refs']]
                hints.append(hint)
    return hints


def compact_notice(hints):
    """Bound only the optional reminder, never ordinary recall or full tool reads."""
    message = ('同脑可合并、跨脑可关联；refs是带当前版本的预览，可用于关联。完整组用memory_timelines(hint_id=...)分页查看；'
               '不需整理可dismiss_memory_hint(hint_id)，不影响浮现，新增成员再提醒。')
    previews = []
    for hint in hints[:3]:
        preview = {**hint, 'topic': hint['topic'][:48], 'topic_truncated': len(hint['topic']) > 48,
                   'refs': hint['refs'][:3], 'memory_count': len(hint['refs']),
                   'refs_truncated': len(hint['refs']) > 3}
        previews.append(preview)
    result = {'topic_count': len({hint['topic'] for hint in hints}), 'hints': previews,
              'message': message, 'omitted_hint_count': len(hints) - len(previews)}
    def size():
        return len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
    # Real record IDs are short. Still avoid assuming that property here: an
    # oversized preview can shed refs without losing its exact full-group handle.
    while size() > 2400 and previews:
        last = previews[-1]
        if last['refs']:
            last['refs'].pop()
            last['refs_truncated'] = True
        else:
            previews.pop()
            result['omitted_hint_count'] += 1
    return result
