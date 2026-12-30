"""Read-only model advice bound to one native observation, never action authority."""
import hashlib
import json
import math
import re
import time

HEADS = ('intent', 'plan_family', 'query_route', 'error', 'recovery', 'compatibility',
         'document_kind', 'entity_kind', 'field_mapper', 'autofill_match', 'relevance', 'answerability')


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def _sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def make_observation(facts, answer, state, uncertainty, sources):
    citations = []
    memory, cpu = facts.get('memory', {}), facts.get('cpu', {})
    for path in sources:
        lines = []
        if path == '/proc/meminfo':
            for key, label in [('available_kb', 'Available RAM'), ('total_kb', 'Kernel-reported total RAM')]:
                if type(memory.get(key)) is int:
                    lines.append(f'{label}: {memory[key]} kB')
        elif path == '/proc/cpuinfo':
            if isinstance(cpu.get('model'), str):
                lines.append('CPU model: ' + cpu['model'])
            if type(cpu.get('logical_processors')) is int:
                lines.append('CPU logical processors: ' + str(cpu['logical_processors']))
        elif path == '/proc/net/dev':
            for item in facts.get('network', []):
                lines.append(json.dumps(item, sort_keys=True))
        elif path == 'os.uname()':
            lines = [str(k) + ': ' + str(v) for k, v in facts.get('identity', {}).items()]
        else:
            for item in facts.get('network', []):
                if path == '/sys/class/net/' + str(item.get('name')) + '/operstate' and item.get('operstate'):
                    lines.append('Link state: ' + item['operstate'])
        text = '\n'.join(lines)
        if text and len(text.encode('utf-8')) <= 4096:
            citations.append(dict(path=path, text=text, sha256=_sha(text), source_kind='kernel_snapshot'))
    value = dict(kind='system_status', facts=facts, citations=citations,
                 baseline=dict(answer=answer, state=state, uncertainty=uncertainty),
                 collected_monotonic=time.monotonic())
    if len(_encoded(value)) > 12000:
        raise ValueError('native observation exceeds worker bound')
    value['snapshot_sha256'] = hashlib.sha256(_encoded(value)).hexdigest()
    return value


def validate_observation(value):
    if not isinstance(value, dict) or value.get('kind') != 'system_status':
        raise ValueError('unregistered model observation')
    unsigned = {k: v for k, v in value.items() if k != 'snapshot_sha256'}
    if len(_encoded(unsigned)) > 12000 or hashlib.sha256(_encoded(unsigned)).hexdigest() != value.get('snapshot_sha256'):
        raise ValueError('observation digest differs')
    when = value.get('collected_monotonic')
    if type(when) not in (int, float) or not 0 <= time.monotonic() - when <= 60:
        raise ValueError('observation expired')
    if not isinstance(value.get('facts'), dict) or not isinstance(value.get('baseline'), dict):
        raise ValueError('observation shape differs')
    citations = value.get('citations')
    if not isinstance(citations, list) or len(citations) > 36:
        raise ValueError('observation citation shape differs')
    for citation in citations:
        if (not isinstance(citation, dict) or not isinstance(citation.get('text'), str)
                or not citation['text'] or len(citation['text'].encode('utf-8')) > 4096
                or citation.get('path') not in value['facts'].get('sources', [])
                or citation.get('sha256') != _sha(citation['text'])):
            raise ValueError('observation citation differs')
    return value


def evidence_for(query, observed):
    citations = observed['citations']
    lower = query.casefold()
    path = ('/proc/cpuinfo' if re.search(r'\b(cpu|processor)\b', lower)
            else '/proc/net/dev' if re.search(r'\b(network|wifi|ethernet|connection)\b', lower)
            else '/proc/meminfo')
    return next((c for c in citations if c['path'] == path), citations[0] if citations else None)


def evidence_supported(heads):
    for name, label in [('relevance', 'relevant'), ('answerability', 'supported')]:
        value = heads.get(name, {})
        score = value.get('score')
        if (value.get('label') != label or value.get('decision') != 'CANDIDATE'
                or value.get('input_truncated') is not False
                or type(score) not in (int, float) or not math.isfinite(score) or not .8 <= score <= 1):
            return False
    return True


def merge_observed_result(baseline, observed, candidate):
    """Only an exact captured quote can replace facts; models cannot add effects."""
    validate_observation(observed)
    result = {k: v for k, v in baseline.items() if k != 'observed'}
    result['citations'] = observed['citations']
    advice = candidate.get('model_advisory', {}) if isinstance(candidate, dict) else {}
    if not isinstance(advice, dict):
        advice = {}
    route, grounded, heads = (advice.get(k, {}) for k in ('route', 'grounded', 'semantic_heads'))
    if not isinstance(grounded, dict):
        grounded = {}
    accepted = False
    digest = observed['snapshot_sha256']
    if (isinstance(route, dict) and isinstance(heads, dict)
            and route.get('label') in {'system', 'diagnose'} and route.get('decision') == 'CANDIDATE'
            and route.get('advisory_only') is True and route.get('snapshot_sha256') == digest
            and set(heads) == set(HEADS)
            and evidence_supported(heads)
            and all(isinstance(v, dict) and v.get('advisory_only') is True
                    and v.get('snapshot_sha256') == digest for v in heads.values())
            and grounded.get('state') == 'GROUNDED_CANDIDATE' and grounded.get('snapshot_sha256') == digest
            and grounded.get('citation') in observed['citations']
            and not candidate.get('actions') and 'auto_confirm' not in candidate):
        answer = grounded.get('answer')
        text = grounded['citation']['text']
        match = (re.search(r'(?<!\w)' + re.escape(answer.strip()) + r'(?!\w)', text, re.I)
                 if isinstance(answer, str) and answer.strip() else None)
        if match:
            result.update(answer=text[match.start():match.end()], answer_source='observed_grounded_candidate')
            accepted = True
    if not accepted and grounded.get('state') == 'GROUNDED_CANDIDATE':
        grounded = {**grounded, 'state': 'REJECTED'}
    result['model_advisory'] = {**advice, 'grounded': grounded, 'authority_granted': False,
                                'snapshot_sha256': digest, 'accepted_answer': accepted}
    return result
