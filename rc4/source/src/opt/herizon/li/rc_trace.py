"""Small per-window last-turn diagnostic. Never retain text, paths or excerpts."""
import re

_SOURCES = {
    'reference': 'Built-in reference',
    'calculator': 'Built-in calculator',
    'local_answers': 'Local system probe or built-in language helper',
    'documents': 'Local document permissions and excerpts',
    'document_review': 'Local document action review',
    'safety': 'Local policy or safety response',
    'memory': 'Conversation memory',
    'desktop_help': 'Built-in desktop guidance',
    'security_help': 'Built-in safety guidance',
    'task_help': 'Built-in task helper',
    'writing': 'Built-in writing helper',
    'guide': 'Built-in guide',
    'manual': 'Installed manual',
    'local_model': 'Local Qwen model',
    'draft': 'Draft generation',
    'action_guard': 'Action check',
    'policy_guard': 'Response safety check',
    'uncertainty': 'Uncertainty or command check',
    'observation_ack': 'Local acknowledgment after generation',
    'product_identity': 'Installed assistant identity',
    'local_context': 'Local context',
    'desktop': 'Desktop control',
    'command': 'Local command',
    'command_demo': 'Command demonstration',
    'command_help': 'Installed command help',
    'system_clock': 'System clock',
    'noca': 'Optional NOCA adapter',
}
_LABEL = re.compile(r'[a-zA-Z0-9_.-]{1,64}\Z')
_ID = re.compile(r'(?:s-[a-f0-9]{16}-)?[a-f0-9-]{8,64}\Z')


def describe(result, slash, elapsed):
    """Copy only allowlisted counters, identifiers, route names and classifier labels."""
    heads = result.get('heads')
    heads = heads if isinstance(heads, dict) else {}
    route = heads.get('source') or heads.get('route') or ('command' if slash else '')
    source = _SOURCES.get(route, 'No detailed route reported') if isinstance(route, str) else 'Route unavailable'
    lines = ['Answer source: ' + source]
    for key, label in (('turn_id','Turn'), ('request_id','Service request')):
        identifier = result.get(key)
        if isinstance(identifier, str) and _ID.fullmatch(identifier):
            lines.append(f'{label}: {identifier}')
    predictions = heads.get('consulted')
    if isinstance(predictions, dict):
        for name in ('intent', 'error', 'recovery', 'compatibility'):
            label = predictions.get(name)
            if isinstance(label, str) and _LABEL.fullmatch(label):
                lines.append(f'Classifier {name}: {label}')
    if not any(s.startswith('Classifier ') for s in lines):
        lines.append('No classifier labels were reported for this turn.')
    if heads.get('generated') is True:
        lines.append('A local model response was generated before final checks.')
    usage = result.get('usage')
    if isinstance(usage, dict) and type(usage.get('completion_tokens')) is int:
        lines.append(f"Generated tokens: {usage['completion_tokens']}")
    lines.append(f'Elapsed: {elapsed} ms')
    return '\n'.join(lines)
