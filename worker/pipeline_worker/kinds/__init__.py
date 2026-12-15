"""Task kinds: how to build, check and pre-screen one sort of task. Nothing in the running workflow uses them yet."""
from ..platforms.profile import Profile
from .terminalcraft import TerminalCraftKind

KINDS = {TerminalCraftKind.kind: TerminalCraftKind}


def load_kind(profile: Profile, **kwargs):
    """The Kind a profile names."""
    try:
        cls = KINDS[profile.kind]
    except KeyError:
        raise ValueError(f"no kind {profile.kind!r} (known: {', '.join(sorted(KINDS))})") from None
    return cls(profile, **kwargs)


__all__ = ["KINDS", "TerminalCraftKind", "load_kind"]
