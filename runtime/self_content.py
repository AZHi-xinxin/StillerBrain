"""Lossless views of AI-authored content. Storage keeps the submitted JSON intact."""
from collections.abc import Mapping
import json


def text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def parts(content):
    return dict(content) if isinstance(content, Mapping) else {'active_identity_capsule': content}


def facet_map(value):
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, list):
        return {str(i + 1): item for i, item in enumerate(value)}
    return {} if value is None else {'facets': value}


def object_view(value):
    return dict(value) if isinstance(value, Mapping) else {'text': value}


def project_thought_entries(value, *, enabled):
    """Disposable automatic-input view; exact reads and authored storage stay intact.

    Only the explicit v1 pair has a removable thought. Ordinary JSON (including
    unknown versions and incomplete pairs) remains ordinary author content.
    Arrays provide order even when the outer frame uses canonical sorted keys.
    """
    if isinstance(value, Mapping):
        if value.get('$st_entry') == 'thought_definition/v1' and 'definition' in value:
            output = []
            thought = value.get('thought')
            empty = (thought is None or isinstance(thought, str) and not thought.strip()
                     or isinstance(thought, (list, Mapping)) and not thought)
            if enabled and not empty:
                output.append({'自我定义的思考': project_thought_entries(thought, enabled=enabled)})
                output.append({'对应定义': project_thought_entries(value['definition'], enabled=enabled)})
            else:
                output.append({'定义': project_thought_entries(value['definition'], enabled=enabled)})
            extra = {k: project_thought_entries(v, enabled=enabled) for k, v in value.items()
                     if k not in {'$st_entry', 'thought', 'definition'}}
            if extra:
                output.append(extra)
            return output
        return {k: project_thought_entries(v, enabled=enabled) for k, v in value.items()}
    if isinstance(value, list):
        return [project_thought_entries(v, enabled=enabled) for v in value]
    return value


def stable_view(content, facets=None, *, thought_enabled=None):
    # Unknown author fields remain visible; framework metadata stays in exact reads.
    # Separate the framework's top-level keys before wrapping a root pair. Otherwise
    # its unselected facets would become capsule extras and bypass facet selection.
    # These same names inside nested author entries are ordinary author fields.
    source = {k: v for k, v in parts(content).items()
              if k not in {'schema_version', 'anchor_references', 'facet_recall', 'facets'}}
    # A top-level pair is one authored entry. None retains legacy exact views.
    result = parts(source if thought_enabled is None else
                   project_thought_entries(source, enabled=thought_enabled))
    result.setdefault('boot_anchor', {})
    result.setdefault('active_identity_capsule', {})
    result['facets'] = facets or {}
    return result
