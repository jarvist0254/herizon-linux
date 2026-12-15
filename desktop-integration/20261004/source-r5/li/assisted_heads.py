"""Read-only Q-RAG bridge and current-evidence autofill previews."""
import json
from pathlib import Path
from urllib.request import Request, urlopen

from li.os_runtime import safe_read, now
from li.assisted_fill import suggest_fields


def _read_selected(path, roots):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError('absolute evidence path required')
    for root in roots:
        root = Path(root).resolve()
        try:
            relative = path.relative_to(root).as_posix()
            data, identity = safe_read(root, relative)
            return data, identity
        except (ValueError, OSError):
            continue
    raise ValueError('evidence outside selected roots or unavailable')


def verify_citations(citations, roots):
    current = []
    for citation in citations[:32]:
        try:
            data, identity = _read_selected(citation['path'], roots)
            if identity.digest != citation['sha256']:
                continue
            lines = data.decode('utf-8').splitlines()
            start, end = citation['start'], citation['end']
            if not 1 <= start <= end <= len(lines):
                continue
            text = '\n'.join(lines[start-1:end])
            if text != citation['text']:
                continue
            current.append(dict(citation, current=True, observed_at=now()))
        except (KeyError, ValueError, OSError, UnicodeError):
            continue
    return current


def _request(payload):
    body = json.dumps(payload).encode('utf-8')
    req = Request('http://127.0.0.1:8765/v1/search', data=body, headers={'Content-Type':'application/json'})
    with urlopen(req, timeout=4) as response:
        data = response.read(1048577)
    if len(data)>1048576:
        raise ValueError('Q-RAG response exceeds bound')
    return json.loads(data)


def qrag_citations(query, roots, request=None):
    if len(query)>512:
        raise ValueError('Q-RAG query exceeds bound')
    request = request or _request
    try:
        result = request(dict(query=query,limit=16,candidate_cap=64,verification='top_hits',mode='auto',format='json'))
        if not isinstance(result,dict) or not isinstance(result.get('hits',[]),list):
            raise ValueError('invalid Q-RAG response schema')
        citations = []; seen = set()
        for hit in result.get('hits', [])[:16]:
            if not isinstance(hit,dict):
                continue
            path = hit.get('path')
            if not isinstance(path,str) or not path or len(path)>4096 or path in seen:
                continue
            try:
                data, identity = _read_selected(path, roots)
            except (ValueError, OSError):
                continue
            text = data.decode('utf-8'); lines = text.splitlines()
            if not lines:
                continue
            # The service indexes paths, not passage bytes. Its line_number is
            # a manifest location, not a line in this file. Read bounded current
            # content rather than manufacturing a passage from that number.
            citations.append(dict(path=path,start=1,end=len(lines),text='\n'.join(lines),
                                  sha256=identity.digest,current=True,observed_at=now(),source='qrag_path_current_read'))
            seen.add(path)
        return dict(state='AVAILABLE' if citations else 'INSUFFICIENT_EVIDENCE',
                    service_status=result.get('status'),citations=verify_citations(citations,roots))
    except (OSError, ValueError, UnicodeError) as exc:
        return dict(state='NOT_CHECKED',reason=type(exc).__name__,citations=[])


def preview(runtime, query, fields, predictor, use_qrag=False):
    local = runtime.retrieve(query)
    citations = local['citations']
    qrag = qrag_citations(query,runtime.roots) if use_qrag else dict(state='NOT_REQUESTED',citations=[])
    citations.extend(qrag['citations'])
    verified = verify_citations(citations,runtime.roots)
    result = suggest_fields(fields,verified,predictor)
    current = verify_citations(verified,runtime.roots)
    identities = {(hit['path'],hit['start'],hit['end'],hit['sha256']) for hit in current}
    for field in result['fields']:
        citation = field.get('citation')
        if citation and (citation['path'],citation['start'],citation['end'],citation['sha256']) not in identities:
            field.update(value=None,reason='STALE_EVIDENCE')
            field.pop('citation',None)
    result.update(query=query,qrag_state=qrag['state'],current_citations=len(current))
    return result
