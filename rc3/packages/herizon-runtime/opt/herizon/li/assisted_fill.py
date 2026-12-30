"""Typed regex candidates plus advisory learned field mapping; preview only."""
import ipaddress
import re
from urllib.parse import urlsplit

SENSITIVE = re.compile(r'password|passwd|secret|token|credential|private.?key|security.?code', re.I)
PATTERNS = {
    'email': r'(?<![\w@])[-\w.+]+@(?:[\w-]+\.)+[A-Za-z]{2,}(?![\w@])',
    'url': r'https?://[^\s<>"\']+',
    'phone': r'(?<!\w)\+\d{1,3}[- ]\d{3}[- ]\d{3}[- ]\d{4}(?!\w)',
    'ipv4': r'(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])',
    'path': r'(?<![\w])(?:[A-Za-z]:[\\/]|/home/|/opt/|/var/)[^\s<>"\']+',
    'date': r'(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)',
    'version': r'(?<![\w.])\d+\.\d+\.\d+(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?![\w.+-])',
    'gpu': r'(?:NVIDIA\s+)?(?:GeForce\s+)?RTX\s+\d{4}(?:\s*Ti)?',
}
FIELD_HINTS = {
    'email': r'\b(?:e[- ]?mail|electronic mail|inbox|correspondence|reply)\b',
    'phone': r'\b(?:phone|telephone|mobile|cellular|call|contact number)\b',
    'url': r'\b(?:url|website|web|homepage|home page|site|link)\b',
    'ipv4': r'\b(?:ip|ipv4|four octet|dotted decimal)\b',
    'path': r'\b(?:path|directory|folder|filename|filesystem|file location|file is stored|document location)\b',
    'date': r'\b(?:date|calendar|day|when.*released)\b',
    'version': r'\b(?:version|release number|release identifier|revision|release string)\b',
    'gpu': r'\b(?:gpu|graphics|video card|accelerator)\b',
}
CANDIDATE_LABELS = dict(email='Contact email',phone='Phone number',url='Website URL',
                        ipv4='IPv4 address',path='File path',date='Release date',
                        version='Software version',gpu='GPU model')


def valid_url(value):
    try:
        parsed=urlsplit(value)
        host=parsed.hostname
        if not host or parsed.username is not None or parsed.password is not None or '\\' in value:
            return False
        if parsed.port is not None and not 1<=parsed.port<=65535:
            return False
        if ':' in host or re.fullmatch(r'(?:\d+\.){3}\d+',host):
            ipaddress.ip_address(host)
        else:
            host=host.encode('idna').decode('ascii').rstrip('.')
            if not host or len(host)>253 or any(not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?',part)
                                               for part in host.split('.')):
                return False
        return parsed.scheme in {'http','https'}
    except (ValueError,UnicodeError):
        return False


def complete_path_candidates(text):
    """Spaces require quotes or a clear whole-line path field, never a prefix."""
    candidates=[];spans=[]
    labelled=r'(?im)^\s*(?:file path|source path|directory path|folder location|document location|source location|path)\s*[:=]\s*(.+?)\s*$'
    quoted=r'(?P<quote>["\'])(?P<value>(?:[A-Za-z]:[\\/]|/home/|/opt/|/var/)[^"\'\r\n]+)(?P=quote)'
    for pattern in [labelled,quoted]:
        for match in re.finditer(pattern,text):
            value=(match.group('value') if pattern==quoted else match.group(1)).strip()
            if len(value)>=2 and value[0] in {'"',"'"} and value[-1]==value[0]:
                value=value[1:-1]
            if not re.match(r'^(?:[A-Za-z]:[\\/]|/home/|/opt/|/var/)',value) or re.search(r'[\x00-\x1f<>"|?*]',value):
                continue
            # Never consume a trailing prose sentence as a labelled filename.
            if not value or value.endswith('.'):
                continue
            candidates.append(dict(kind='path',value=value,offset=match.start()))
            spans.append(match.span())
    return candidates,spans


def extract_candidates(text):
    if len(text) > 262144:
        raise ValueError('citation exceeds text bound')
    results,complete_spans = complete_path_candidates(text)
    url_spans=[m.span() for m in re.finditer(PATTERNS['url'],text)]
    for kind, pattern in PATTERNS.items():
        for match in re.finditer(pattern, text):
            if kind!='url' and any(start<=match.start()<end for start,end in url_spans):
                continue
            if kind=='path' and any(start<=match.start()<end for start,end in complete_spans):
                continue
            value = match.group() if kind=='url' else match.group().rstrip('.,;)]')
            if kind == 'url' and not valid_url(value):
                continue
            if kind=='path':
                suffix=text[match.end():].split('\n',1)[0].strip()
                if re.match(r'^[A-Za-z]:',value) and suffix:
                    continue
                if suffix and re.search(r'[\\/.]',suffix.split()[0]):
                    continue
            if kind == 'ipv4':
                try:
                    ipaddress.IPv4Address(value)
                except ValueError:
                    continue
            if kind == 'date':
                from datetime import date
                try:
                    date.fromisoformat(value)
                except ValueError:
                    continue
            results.append(dict(kind=kind, value=value, offset=match.start()))
    return results


def suggest_fields(fields, citations, predictor, minimum_score=.8):
    if len(fields) > 64 or len(citations) > 32:
        raise ValueError('preview bound exceeded')
    candidates = []
    for citation in citations:
        if citation.get('current') is not True:
            continue
        for candidate in extract_candidates(citation['text']):
            candidates.append(dict(candidate, citation=citation))
    results = []
    for field in fields:
        field = str(field)
        row = dict(field=field, value=None)
        if len(field) > 256 or SENSITIVE.search(field):
            row['reason'] = 'SENSITIVE_FIELD'
        else:
            hints = {kind for kind, pattern in FIELD_HINTS.items() if re.search(pattern, field, re.I)}
            if len(hints) != 1:
                row['reason'] = 'AMBIGUOUS_FIELD' if len(hints)>1 else 'UNSUPPORTED_FIELD'
                results.append(row)
                continue
            prediction = predictor('field_mapper', field)
            kind = prediction['label']; score = prediction['score']
            matches = [c for c in candidates if c['kind'] == kind]
            distinct = {c['value'] for c in matches}
            if kind == 'unknown' or kind not in hints or score < minimum_score:
                row['reason'] = 'UNSUPPORTED_FIELD'
            elif len(distinct) > 1:
                row['reason'] = 'AMBIGUOUS'
            elif not matches:
                row['reason'] = 'NO_CURRENT_EVIDENCE'
            else:
                item = matches[0]
                # Describe the regex-verified candidate type, independently of
                # the form label. This is the model's trained inference contract.
                verdict = predictor('autofill_match', field, f'{CANDIDATE_LABELS[item["kind"]]}: {item["value"]}')
                if verdict['label'] != 'match' or verdict['score'] < minimum_score:
                    row['reason'] = 'MODEL_ABSTAINED'
                else:
                    row.update(value=item['value'], kind=kind, reason='SOURCED_SUGGESTION',
                               citation={k: item['citation'][k] for k in ('path', 'start', 'end', 'sha256')})
        results.append(row)
    return dict(state='PREVIEW', fields=results, submitted=False,
                confidence_note='Scores are uncalibrated advisory probabilities, not verification or permission.')
