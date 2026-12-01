"""Bounded, stateless timeline reads. Cursors are data, never authorization.

Every continuation re-runs the owner's ordinary read and compares its snapshot.
No memory, wake bundle, cache or pagination table is written here.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import zlib
from datetime import datetime, timezone

PAGE_BYTES = 16 * 1024
CURSOR_CHARS = 8192
CURSOR_RAW_BYTES = 128 * 1024
ATOM_BYTES = 3072
PREFIX = 'mt1_'
SORT_VERSION = 2


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def page_size(value):
    # FastMCP emits indented JSON text. Count that representation, including
    # cursors and all metadata, rather than its smaller compact equivalent.
    return len(json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8'))


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def _cursor(data):
    raw = encoded(data)
    token = PREFIX + base64.urlsafe_b64encode(zlib.compress(raw)).decode('ascii').rstrip('=')
    if len(raw) > CURSOR_RAW_BYTES or len(token) > CURSOR_CHARS:
        raise ValueError('memory_timeline_selection_too_large')
    return token


def decode_cursor(token, scope):
    """Validate before any database read; bounded decompression also rejects bombs."""
    if not isinstance(token, str) or len(token) > CURSOR_CHARS or not re.fullmatch(r'mt1_[A-Za-z0-9_-]+', token):
        raise ValueError('invalid_memory_timeline_cursor')
    try:
        packed = base64.b64decode(token[4:] + '=' * (-len(token[4:]) % 4), altchars=b'-_', validate=True)
        inflater = zlib.decompressobj()
        raw = inflater.decompress(packed, CURSOR_RAW_BYTES + 1)
        if len(raw) > CURSOR_RAW_BYTES or not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
            raise ValueError()
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError()
        # A previous overview offset refers to the old count-first order. Never
        # reuse it against recent-first results and silently skip/repeat groups.
        if set(value) == {'scope', 'snapshot', 'selection', 'view', 'position', 'group'}:
            raise ValueError('memory_timeline_cursor_expired')
        if set(value) != {'scope', 'snapshot', 'selection', 'view', 'position', 'group', 'sort_version'}:
            raise ValueError()
        if type(value['sort_version']) is not int or value['sort_version'] != SORT_VERSION:
            raise ValueError('memory_timeline_cursor_expired')
        if value['scope'] != digest(list(scope)):
            raise ValueError('memory_timeline_cursor_scope_mismatch')
        if not isinstance(value['snapshot'], str) or not re.fullmatch('[0-9a-f]{64}', value['snapshot']):
            raise ValueError()
        if value['view'] not in ('overview', 'details', 'hints') or type(value['position']) is not int or value['position'] < 0:
            raise ValueError()
        if value['group'] is not None and (value['view'] != 'details' or not isinstance(value['group'], str) or not re.fullmatch('[0-9a-f]{64}', value['group'])):
            raise ValueError()
        selection = value['selection']
        if not isinstance(selection, dict) or set(selection) != {'query','module','refs','include_content','offset','limit','include_archived','hint_id','view','kind'}:
            raise ValueError()
        if not isinstance(selection['query'], str) or (selection['module'] is not None and not isinstance(selection['module'], str)):
            raise ValueError()
        if selection['refs'] is not None and (not isinstance(selection['refs'], list) or not all(isinstance(x, str) for x in selection['refs'])):
            raise ValueError()
        if any(type(selection[k]) is not bool for k in ('include_content', 'include_archived')):
            raise ValueError()
        if type(selection['offset']) is not int or selection['offset'] < 0 or type(selection['limit']) is not int or selection['limit'] < 1:
            raise ValueError()
        if selection['hint_id'] is not None and not isinstance(selection['hint_id'], str):
            raise ValueError()
        if selection['view'] not in ('groups', 'hints') or selection['kind'] not in ('all', 'merge', 'relation'):
            raise ValueError()
        return value
    except (ValueError, TypeError, KeyError, UnicodeError, zlib.error, RecursionError) as exc:
        if str(exc) in {'memory_timeline_cursor_scope_mismatch', 'memory_timeline_cursor_expired'}:
            raise ValueError(str(exc)) from None
        raise ValueError('invalid_memory_timeline_cursor') from None


def _preview_strings(values, count=3, chars=96):
    result = []
    for value in values[:count]:
        # A shortened ref would be a dangerous fake callable reference. Omit it
        # entirely from previews; the full original remains in detail entries.
        if isinstance(value, str) and len(value) <= chars:
            result.append(value)
    return result


def group_preview(group):
    result = {key: group[key] for key in ('module', 'memory_count', 'source_count', 'bound_memory_count', 'merge_suggested')}
    for key in ('title', 'first_event_at', 'last_event_at'):
        value = group[key]
        result[key] = value[:96]
        result[key + '_truncated'] = len(value) > 96
    for key in ('memory_refs', 'bound_memory_refs', 'keywords'):
        result[key] = _preview_strings(group[key])
        result[key + '_count'] = len(group[key])
        result[key + '_truncated'] = len(result[key]) != len(group[key])
    result['timeline_count'] = len(group['timeline'])
    result['prior_summaries_count'] = len(group['prior_summaries'])
    result['summaries_count'] = len(group['summaries'])
    result['summary_preview'] = group['summaries'][-1]['summary'][:160] if group['summaries'] else ''
    result['summary_preview_truncated'] = bool(group['summaries'] and len(group['summaries'][-1]['summary']) > 160)
    result['details_complete'] = False
    return result


def hint_preview(hint):
    return {**{k: hint[k] for k in ('hint_id', 'kind', 'modules', 'action')},
            'topic': hint['topic'][:48], 'topic_truncated': len(hint['topic']) > 48,
            'refs': _preview_strings(hint['refs']), 'memory_count': len(hint['refs']),
            'refs_truncated': len(_preview_strings(hint['refs'])) != len(hint['refs'])}


def group_identity(group):
    return digest(sorted(r.rsplit('@', 1)[0] for r in group['memory_refs']))


def recent_group_key(group):
    """Read-display order only; shared recall/time-line generators are untouched."""
    identity = group_identity(group)
    try:
        stamp = datetime.fromisoformat(group['last_event_at'].replace('Z', '+00:00'))
        stamp = stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=timezone.utc)
        return False, -stamp.timestamp(), identity
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
        return True, 0, identity


def relevant_hints(groups, hints):
    refs = {r.rsplit('@', 1)[0] for g in groups for r in g['memory_refs']}
    return [h for h in hints if any(r.rsplit('@', 1)[0] in refs for r in h['refs'])]


def _atoms(value, path=()):
    """Small values stay readable objects; large fields split without losing type.

    Empty containers/null remain real values. String offsets count Unicode
    characters, not UTF-8 bytes; slices never split a code point.
    """
    if len(encoded(list(path))) > ATOM_BYTES // 2:
        raise ValueError('memory_timeline_field_path_too_large')
    if len(encoded({'path': list(path), 'value': value})) <= ATOM_BYTES:
        yield {'path': list(path), 'value': value}
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from _atoms(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _atoms(child, (*path, index))
    elif isinstance(value, str):
        for offset in range(0, len(value), 384):
            text = value[offset:offset+384]
            yield {'path': list(path), 'text': text, 'offset': offset,
                   'total_characters': len(value), 'complete': offset+len(text) == len(value)}
    else:
        # Native memory fields use fixed keys and ordinary JSON numbers. Do not
        # silently drop an unexpected unrepresentable legacy scalar/path.
        raise ValueError('memory_timeline_field_too_large')


def page_timelines(*, scope, selection, groups, hints, snapshot, semantic_status, cursor=None):
    """Return <=16KiB including every cursor; never mutate full hint membership."""
    selection = cursor['selection'] if cursor is not None else {'view': 'groups', 'kind': 'all', **selection}
    if selection['view'] == 'hints' and not (selection['refs'] or selection['hint_id']):
        # Unrelated groups or non-candidate memories do not change this list.
        snapshot = digest(hints)
    base = {'scope': digest(list(scope)), 'snapshot': snapshot, 'selection': selection,
            'view': ('details' if selection['refs'] or selection['hint_id'] else
                     'hints' if selection['view'] == 'hints' else 'overview'),
            'position': selection['offset'], 'group': None, 'sort_version': SORT_VERSION}
    selected_group = None
    if cursor is not None:
        if cursor['group'] is not None:
            selected_group = next((g for g in groups if group_identity(g) == cursor['group']), None)
            if selected_group is None:
                raise ValueError('memory_timeline_cursor_expired')
            snapshot = digest([selected_group, relevant_hints([selected_group], hints)])
        if cursor['snapshot'] != snapshot:
            raise ValueError('memory_timeline_cursor_expired')
        base = cursor
    selection = base['selection']
    def token(**changes):
        return _cursor({**base, **changes})
    if base['view'] == 'hints':
        return _page_hints(hints, base, token, semantic_status)
    result = {'view': base['view'], 'groups': [], 'hints': [], 'total': len(groups),
              'semantic_status': semantic_status, 'has_more': False, 'next_cursor': None,
              'next_offset': None, 'returned_count': 0, 'page_bytes_limit': PAGE_BYTES,
              'notice': '分组只是候选，不代表事实相同。time_basis区分事件日期与存入时间；预览不是完整来源集合。'}
    if base['view'] == 'overview':
        # Reserve the direct hint-list cursor before packing group previews.
        # It uses the same full scope/query snapshot, not just this page's groups.
        result['matching_hint_count'] = len(hints)
        result['hints_cursor'] = token(view='hints', position=0, group=None, snapshot=digest(hints),
            selection={**selection, 'view': 'hints', 'offset': 0}) if hints else None
        # Include final explanatory/count fields while packing, rather than
        # estimating a fixed text reserve that could miss multibyte characters.
        result.update(hint_count=len(hints), omitted_hint_count=len(hints),
                      next_action='更多组只传next_cursor；细读某组只传detail_cursor。想逐条看提示只传hints_cursor；matching_hint_count是本次范围提示总数，hint_count/omitted_hint_count仅计本页组相关提示。hint_id可直接读完整候选，include_content=true含正文。')
        start = base['position']
        if start > len(groups):
            raise ValueError('invalid_memory_timeline_cursor')
        for index in range(start, min(len(groups), start + selection['limit'])):
            candidate = group_preview(groups[index])
            candidate['detail_cursor'] = token(view='details', group=group_identity(groups[index]), position=0,
                snapshot=digest([groups[index], relevant_hints([groups[index]], hints)]))
            result['groups'].append(candidate)
            end = index + 1
            result.update(returned_count=len(result['groups']), has_more=end < len(groups),
                          next_offset=end if end < len(groups) else None,
                          next_cursor=token(position=end) if end < len(groups) else None)
            if page_size(result) > PAGE_BYTES:
                result['groups'].pop()
                if not result['groups']:
                    raise ValueError('memory_timeline_selection_too_large')
                end = index
                result.update(returned_count=len(result['groups']), has_more=True,
                              next_offset=end, next_cursor=token(position=end))
                break
        selected_refs = {r.rsplit('@', 1)[0] for g in groups[start:start+len(result['groups'])] for r in g['memory_refs']}
        candidates = [h for h in hints if any(r.rsplit('@', 1)[0] in selected_refs for r in h['refs'])]
        for hint in candidates[:3]:
            preview = hint_preview(hint)
            result['hints'].append(preview)
            if page_size(result) > PAGE_BYTES:
                result['hints'].pop(); break
        result['hint_count'] = len(candidates)
        result['omitted_hint_count'] = len(candidates) - len(result['hints'])
    else:
        if base['group'] is not None:
            selected = [selected_group]
        else:
            # Offset chooses the first group; a detail traversal then walks
            # all remaining selected groups, not a truncated member subset.
            selected = groups[selection['offset']:]
            # limit still bounds overview groups, not the completeness of a
            # refs/hint detail traversal. Its byte budget bounds every page.
        refs = {r.rsplit('@', 1)[0] for g in selected for r in g['memory_refs']}
        selected_hints = [h for h in hints if any(r.rsplit('@', 1)[0] in refs for r in h['refs'])]
        document = {'groups': selected, 'hints': selected_hints}
        full = {**result, **document, 'details_complete': True, 'returned_count': len(selected),
                'next_action': '已读完本次选择。'}
        # Preserve simple, small detailed reads in their familiar shape.
        if base['position'] == 0 and page_size(full) <= PAGE_BYTES:
            return full
        result.update(groups=[group_preview(g) for g in selected[:1]],
                      selected_group_count=len(selected), hint_count=len(selected_hints),
                      hints=[hint_preview(h) for h in selected_hints[:1]],
                      details_complete=False, entries=[],
                      next_action='只传next_cursor继续。entries.path是完整文档的字段位置；value保留原类型，text按offset连续拼接，total_characters为完整字符数。')
        start = base['position'] if cursor is not None else 0
        result['entry_offset'] = start
        seen = 0
        for index, atom in enumerate(_atoms(document)):
            seen = index + 1
            if index < start:
                continue
            result['entries'].append(atom)
            end = index + 1
            # Conservatively reserve the next cursor's bytes while packing.
            # At natural exhaustion it is removed below.
            result.update(returned_count=len(result['entries']), has_more=True,
                          next_cursor=token(position=end))
            if page_size(result) > PAGE_BYTES:
                result['entries'].pop()
                if not result['entries']:
                    raise ValueError('memory_timeline_selection_too_large')
                result.update(returned_count=len(result['entries']), has_more=True,
                              next_cursor=token(position=index))
                break
        else:
            if start > seen:
                raise ValueError('invalid_memory_timeline_cursor')
            result.update(has_more=False, next_cursor=None)
        result['details_complete'] = not result['has_more']
    if page_size(result) > PAGE_BYTES:
        raise ValueError('memory_timeline_selection_too_large')
    return result


def _page_hints(hints, base, token, semantic_status):
    """An independent candidate list: not the ancillary hints of a group page.

    Membership stays complete in the source hint and is accessible by hint_id.
    This list's byte budget bounds only its explicitly labelled previews.
    """
    start = base['position']
    if start > len(hints):
        raise ValueError('invalid_memory_timeline_cursor')
    result = dict(view='hints', kind=base['selection']['kind'], groups=[], hints=[],
                  total=len(hints), hint_count=len(hints), returned_count=0,
                  offset=start, remaining_count=max(0, len(hints)-start),
                  count_scope='matching_hints', semantic_status=semantic_status,
                  has_more=False, next_cursor=None, next_offset=None,
                  page_bytes_limit=PAGE_BYTES,
                  notice='这是本次筛选的全部未关闭可披露提示；每项refs只是预览，不是完整候选集合。',
                  next_action='只传next_cursor继续提示列表。传hint_id查看该提示完整候选；include_content=true包含正文。')
    for index in range(start, min(len(hints), start+base['selection']['limit'])):
        result['hints'].append(hint_preview(hints[index]))
        end = index+1
        result.update(returned_count=len(result['hints']), remaining_count=len(hints)-end,
                      has_more=end < len(hints), next_offset=end if end < len(hints) else None,
                      next_cursor=token(position=end) if end < len(hints) else None)
        if page_size(result) > PAGE_BYTES:
            result['hints'].pop()
            if not result['hints']:
                raise ValueError('memory_timeline_selection_too_large')
            result.update(returned_count=len(result['hints']), remaining_count=len(hints)-index,
                          has_more=True, next_offset=index, next_cursor=token(position=index))
            break
    if page_size(result) > PAGE_BYTES:
        raise ValueError('memory_timeline_selection_too_large')
    return result
