"""Which requests deserve more than a keypress.

ADR-0007 asks for a distinct confirmation word on destructive actions, so
something has to decide what "destructive" means. That decision lives here
rather than in the panel: the same judgement is wanted for a permission request
coming from an agent and for a sentence about to be sent to one, and duplicating
the patterns is how the two would drift apart.

This is a **tripwire, not a sandbox**. It reads a description an agent wrote, so
it is trivially evadable and cannot be a security boundary -- the provider's own
permission system is the boundary, and Jarvis never bypasses it. What this buys
is that the common irreversible cases stop being one keypress away from a
misheard sentence.

Only patterns that are irreversible or destructive at the tree level are here.
An ordinary edit is not destructive: everything an agent does touches files, and
a prompt that fires on all of them is a prompt nobody reads.
"""

from __future__ import annotations

import re

# Deliberately narrow. `git push` is absent because it is normal, and
# `--force-with-lease` is the safe form; only the history-eating flags match.
_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\brm\b.*(-[a-zA-Z]*[rf]|--recursive|--force)", "recursive or forced delete"),
    (r"\brmdir\b|\bshred\b|\bmkfs\b|\bdd\b\s+.*\bof=", "destroys data on disk"),
    (r"\bgit\b.*\breset\b.*--hard", "discards uncommitted work"),
    (r"\bgit\b.*\bclean\b.*-[a-zA-Z]*[fdx]", "deletes untracked files"),
    (r"\bgit\b.*\bpush\b.*(--force\b(?!-with-lease)|-f\b)", "rewrites remote history"),
    (r"\bgit\b.*\bbranch\b.*-D\b", "deletes a branch unmerged"),
    (r"\bdrop\s+(table|database|schema)\b|\btruncate\s+table\b", "destroys a database object"),
    (r"\bchmod\b.*\b777\b|\bchown\b.*\s-R\b", "opens up or reassigns a whole tree"),
    (r"\b(curl|wget)\b.*\|\s*(ba)?sh\b", "runs code straight off the network"),
    (r"\bsudo\b|\bdoas\b", "runs as root"),
    (r"\bkubectl\b.*\bdelete\b|\bterraform\b.*\b(destroy|apply)\b", "changes infrastructure"),
    (r"\b(npm|cargo)\b.*\bpublish\b|\btwine\b.*\bupload\b", "publishes a release"),
    (r"(^|\s)>\s*/dev/(sd|nvme|disk)", "writes to a raw device"),
)

_COMPILED = tuple((re.compile(pattern, re.IGNORECASE), why) for pattern, why in _PATTERNS)

# What must be typed or spoken to confirm. Not "yes": a false positive on ambient
# speech produces "yes" constantly and never produces this.
CONFIRM_WORD = "confirm"


def why_destructive(text: str) -> str | None:
    """The reason ``text`` looks destructive, or ``None`` if it does not."""
    for pattern, reason in _COMPILED:
        if pattern.search(text):
            return reason
    return None


def is_destructive(text: str) -> bool:
    return why_destructive(text) is not None


def confirms(answer: str) -> bool:
    """Whether ``answer`` is the distinct confirmation word.

    Punctuation and case are forgiven because a transcript adds both, but a
    synonym is not: accepting "yes" here would undo the whole point.
    """
    return answer.strip().strip(".!,;:").casefold() == CONFIRM_WORD


__all__ = ["CONFIRM_WORD", "confirms", "is_destructive", "why_destructive"]
