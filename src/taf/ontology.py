"""A graph of source-linked suggestions, separate from TAF's verified records.

Only labeled fields, checklists and a few explicit sentences are extracted.
The host may supply interpretations of other excerpts. Neither source text nor
an interpretation grants authority, executes actions or satisfies any check.
"""
import hashlib
import json
from pathlib import PurePosixPath
import re
import unicodedata


# Each entry is (relationship, target type, equivalent field names).
_FIELDS = {
    name: (relation, kind)
    for relation, kind, names in (
        ('includes', 'project', 'project|initiative'),
        ('includes', 'deliverable', 'deliverable|deliverables'),
        ('includes', 'process', 'process|workflow|business process'),
        ('includes', 'ticket', 'ticket|ticket id|ticket number|issue id'),
        ('includes', 'case', 'case|case id|case number'),
        ('includes', 'order', 'order id|order number'),
        ('includes', 'record', 'id|record id'),
        ('has_step', 'task', 'task|step|steps|action item|action|work item|milestone'),
        ('for_customer', 'customer', 'client|customer|account'),
        ('owned_by', 'actor', 'owner|assignee|assigned to|responsible|accountable|lead|primary owner|business owner|poc'),
        ('involves', 'team', 'team|department|business unit'),
        ('involves', 'actor', 'actor|contact|stakeholder|role'),
        ('approved_by', 'actor', 'approver|sign off by|approval owner'),
        ('uses', 'system', 'system|systems|tool|tools|platform|application|app|uses'),
        ('uses', 'artifact', 'input|inputs|document|asset|data source'),
        ('requires', 'requirement', 'requirement|requirements|requires|prerequisite|prerequisites'),
        ('depends_on', 'task', 'dependency|dependencies|depends on|predecessor'),
        ('blocked_by', 'blocker', 'blocked by|blocker|blockers|blocking issue'),
        ('accepted_when', 'criterion', 'acceptance|acceptance criteria|acceptance criterion|accepted when|done when|definition of done|success criteria|exit criteria'),
        ('produces', 'outcome', 'outcome|expected outcome|result|goal|objective'),
        ('produces', 'artifact', 'output|outputs'),
        ('follows_rule', 'rule', 'rule|rules|policy|constraint|business rule'),
        ('due_on', 'date', 'due|due date|deadline|target date'),
        ('has_status', 'status', 'status|state'),
    )
    for name in names.split('|')
}
_SINGLE = {'owned_by', 'due_on', 'has_status'}
_CLAIM_FIELDS = {'subject', 'subject_type', 'relation', 'object', 'object_type', 'path', 'line'}
_IDENT = re.compile(r'[a-z][a-z0-9_]{0,47}')
_SECTION_KINDS = {'criterion', 'task', 'requirement', 'blocker', 'rule'}
_DOCUMENTS = {'', '.txt', '.md', '.mdx', '.markdown', '.rst', '.adoc', '.docx', '.yml', '.yaml'}
_TABLES = {'.csv', '.tsv', '.xlsx', '.json'}
_SENTENCE = re.compile(
    r'(.+?) (owns|is responsible for|is owned by|depends on|requires|is blocked by|uses) (.+?)\.?$', re.I | re.A
)
_VERBS = {'owns': 'owner', 'is responsible for': 'owner', 'is owned by': 'owner',
          'depends on': 'depends on', 'requires': 'requires', 'is blocked by': 'blocked by', 'uses': 'uses'}


def _clean(text):
    return ' '.join(unicodedata.normalize('NFC', text).split())


def _key(text):
    text = re.sub(r'([a-z])([A-Z])', r'\1 \2', text)
    return _clean(re.sub(r'[_-]', ' ', text.strip(' #*_`:\t'))).casefold().removesuffix(' name')


def _id(prefix, *parts):
    raw = json.dumps(parts, sort_keys=True, separators=(',', ':')).encode()
    return prefix + '-' + hashlib.sha256(raw).hexdigest()[:20]


def _fields(text):
    """Recognize intake's labelled table cells, Markdown, and key=value notes."""
    fields = []
    for field in re.split(r'\s+\|\s+|;\s+(?=[^;:|=]{1,32}[:=])', text):
        match = re.fullmatch(r'([^:|=]{1,40})\s*(?:[:=]| [–—-] )\s*(.+)', field)
        if not match:
            continue
        pair = _FIELDS.get(_key(match[1]))
        value = match[2].strip(' *`')
        if pair and value and value != 'null' and not value.endswith('…'):
            fields.append((*pair, value))
    return fields


def _observations(goal, source):
    """Yield line, subject, relation, object. Keep table rows independent."""
    suffix = PurePosixPath(source['path']).suffix.lower()
    # Source code remains available for explicit claims. Treating variables
    # like status = ... as business data would create false contradictions.
    if suffix not in _DOCUMENTS and suffix not in _TABLES:
        return
    project = group = current = goal
    customer = None
    section = None

    def entity(kind, label):
        # Same task names recur across accounts. Scope them only to a named
        # project or customer in the source, never a guessed identity.
        parent = project if project != goal else customer
        if parent and kind in {'task', 'process', 'ticket', 'case', 'order', 'record'}:
            return kind, label, (parent[0], parent[1].casefold())
        return kind, label

    table = suffix in _TABLES
    for excerpt in sorted(source['excerpts'], key=lambda item: item['line']):
        line = excerpt['line']
        text = _clean(excerpt['text'])
        if not text:
            continue
        row = table or ' | ' in text
        if row:
            project = group = current = goal
            section = customer = None
        bullet = re.match(r'^(?:[-*+] |\d+[.)] )', text)
        if bullet:
            text = text[bullet.end():]
        checkbox = re.fullmatch(r'\[([ xX])\] (.+)', text)
        if checkbox:
            relation, kind = section or ('has_step', 'task')
            current = entity(kind, checkbox[2])
            yield line, group, relation, current
            yield line, current, 'has_status', ('status', 'checked' if checkbox[1].strip() else 'unchecked')
            continue
        heading = text.startswith('#') or text.endswith(':')
        if heading:
            section = _FIELDS.get(_key(text))
            if section and section[1] in _SECTION_KINDS:
                current = group
                continue
            section = None
        fields = _fields(text)
        if not fields:
            if section and bullet:
                relation, kind = section
                yield line, group, relation, entity(kind, text)
                continue
            if row or len(text) > 180 or re.search(r'[.!?] |[;`…]', text):
                continue
            sentence = _SENTENCE.fullmatch(text)
            if sentence:
                left, verb, right = sentence.groups()
                verb = verb.casefold()
                if verb in ('owns', 'is responsible for'):
                    left, right = right, left
                subject = next((x for x in (current, group, project, goal)
                                if x[1].casefold() == left.casefold()), entity('task', left))
                relation, kind = _FIELDS[_VERBS[verb]]
                yield line, subject, relation, entity(kind, right)
            continue

        # Apply entity fields before attributes, independent of column order.
        customer = next(((kind, label) for _, kind, label in fields if kind == 'customer'), customer)
        for level in ('project', 'deliverable', 'process', 'ticket', 'case', 'order', 'record', 'task'):
            for relation, kind, label in fields:
                if kind != level or relation not in {'includes', 'has_step'}:
                    continue
                if kind in {'ticket', 'case', 'order', 'record'} and not label.casefold().startswith(kind + ' '):
                    label = kind.title() + ' ' + label
                current = entity(kind, label)
                if kind == 'project':
                    yield line, goal, relation, current
                    project = group = current
                elif kind == 'task':
                    yield line, group, relation, current
                else:
                    yield line, project, relation, current
                    group = current
        # A directory row like "System: CRM | Owner: Ari" has its own
        # subject even without a project, workflow or task column.
        topic = next(((kind, name) for _, kind, name in fields
                      if kind in {'customer', 'system', 'team', 'artifact'}), None)
        for relation, kind, label in fields:
            if relation in {'includes', 'has_step'}:
                continue
            subject = project if kind == 'customer' and project != goal else current
            if row and current == goal and topic and relation in _SINGLE:
                subject = topic
            elif row and current == goal and not topic and relation in _SINGLE:
                subject = ('record', f"{source['path']} row {line}")
                yield line, goal, 'includes', subject
            yield line, subject, relation, entity(kind, label)


def _index(sources):
    refs = {}
    if not isinstance(sources, list):
        raise ValueError('sources must be an array')
    for source in sources:
        if not isinstance(source, dict) or not isinstance(source.get('excerpts'), list):
            raise ValueError('Expected source with excerpts')
        path = source.get('path')
        digest = source.get('sha256')
        if (not isinstance(path, str) or not path.strip() or PurePosixPath(path).is_absolute()
                or '..' in PurePosixPath(path).parts or path in refs
                or not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest)):
            raise ValueError('Expected unique source path and SHA-256 digest')
        refs[path] = {}
        for item in source['excerpts']:
            line = item.get('line') if isinstance(item, dict) else None
            if type(line) is not int or line < 1 or not isinstance(item.get('text'), str):
                raise ValueError('Expected excerpt text and a positive line number')
            refs[path][line] = {'path': path, 'line': line, 'sha256': digest}
    return refs


def _claim(item, refs):
    if not isinstance(item, dict) or set(item) != _CLAIM_FIELDS:
        raise ValueError('Expected subject, subject_type, relation, object, object_type, path and line')
    for field in ('subject_type', 'relation', 'object_type'):
        if not isinstance(item[field], str) or not _IDENT.fullmatch(item[field]):
            raise ValueError(f'Expected snake_case {field} up to 48 characters')
    for field in ('subject', 'object'):
        value = item[field]
        if not isinstance(value, str) or not value.strip() or len(value) > 500 or '\x00' in value:
            raise ValueError(f'Expected a nonempty {field} label up to 500 characters')
    path, line = item['path'], item['line']
    if not isinstance(path, str) or type(line) is not int or line not in refs.get(path, {}):
        raise ValueError('Claim must cite a source path and line in the selected excerpts')
    return ((item['subject_type'], _clean(item['subject'])), item['relation'],
            (item['object_type'], _clean(item['object'])), refs[path][line])


def build_map(goal: str, sources: list[dict], claims: list[dict] | None = None) -> dict:
    """Return a deterministic business graph. References identify excerpts, not proof."""
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError('Expected a nonempty deliverable')
    if claims is None:
        claims = []
    if not isinstance(claims, list) or len(claims) > 500:
        raise ValueError('Expected an array of at most 500 supplemental claims')
    refs = _index(sources)
    nodes, edges, scoped = {}, {}, {}

    def node(entity, pointer=None):
        kind, label, *scope = entity
        key = _id(kind, label.casefold(), *scope)
        if pointer:
            # A proposed edge can refer to a scoped entity on the same line.
            at = (pointer['path'], pointer['line'], kind, label.casefold())
            if scope:
                scoped[at] = key
            else:
                key = scoped.get(at, key)
        nodes.setdefault(key, {'id': key, 'type': kind, 'label': label})
        return key

    def connect(subject, relation, target, pointer, method):
        start, end = node(subject, pointer), node(target, pointer)
        if start == end and relation == 'includes':
            return
        key = (start, relation, end)
        edge = edges.setdefault(key, {'from': start, 'relation': relation, 'to': end,
                                      'sources': {}, 'methods': set()})
        edge['sources'][pointer['path'], pointer['line']] = pointer
        edge['methods'].add(method)

    root = ('deliverable', _clean(goal))
    node(root)
    for source in sorted(sources, key=lambda item: item['path']):
        for line, subject, relation, target in _observations(root, source):
            connect(subject, relation, target, refs[source['path']][line], 'extracted')
    for claim in claims:
        connect(*_claim(claim, refs), 'proposed')

    candidates = {}
    for start, relation, end in sorted(edges):
        edge = edges[start, relation, end]
        edge['sources'] = [edge['sources'][key] for key in sorted(edge['sources'])]
        edge['methods'] = sorted(edge['methods'])
        if relation in _SINGLE:
            candidates.setdefault((start, relation), []).append({
                'to': end, 'label': nodes[end]['label'], 'sources': edge['sources']
            })
    conflicts = [{'id': _id('conflict', subject, relation, values), 'from': subject,
                  'relation': relation, 'values': values}
                 for (subject, relation), values in candidates.items() if len(values) > 1]
    return {'nodes': list(nodes.values()), 'edges': list(edges.values()), 'conflicts': conflicts}
