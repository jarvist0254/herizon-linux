"""Typed choices for NOCA. A transcript never supplies a selection."""
from types import MappingProxyType

CHOICES=MappingProxyType({
    'status':'Check availability',
    'capabilities':'List supported operations',
    'diagnostics':'Inspect local dependencies',
    'test':'Run the isolated observation test',
    'cancel':'Stop the current NOCA test',
})
CAUTION=('English recognition can miss words, including "not". '
         'Choose only what you intend. Nothing has been sent.')


def draft(selection):
    """Selection must originate from a keyboard or explicit menu choice."""
    if type(selection) is not str or selection not in CHOICES:
        return ''
    return '/noca '+selection

