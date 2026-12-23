"""OS integration adapters.

ARCHITECTURE.md §12's logical implementation map names ``li/integrations/windows/``,
``li/integrations/mail/`` and ``li/integrations/linux/`` as the "if absent" homes for
platform adapters, and §12's own instruction is "Do not create parallel
implementations if equivalents exist."  These packages therefore do not re-implement
the capability broker, the coordinator or the voice session: they supply the
*injected* seams those modules already expose.  See
``li/integrations/linux/__init__.py`` for the port map.
"""
from __future__ import annotations

__all__: list[str] = []
