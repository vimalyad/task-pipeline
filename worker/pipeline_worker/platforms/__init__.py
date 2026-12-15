"""Platform-agnostic contracts: profiles, kinds, connectors and normalised results. The swe package (the SweBuild
activity and `pipeline helix`) reads the helix-swe-multimodal profile and reaches Helix only through call()."""
from .contracts import ACTION_MODES, Capability, Connector, Kind, Outcome, call, conformance_problems
from .fake import FakeConnector
from .helix import HelixConnector
from .profile import PROFILES_DIR, Profile, ProfileError, Stage, list_profiles, load_profile
from .realm import RealmConnector
from .results import CheckResult, DeskItem, EvalResult, ReviewPoint, ladder_from_results
from .tiers import RuleError, TierRules, compile_expr

__all__ = [
    "ACTION_MODES", "Capability", "CheckResult", "Connector", "DeskItem", "EvalResult", "FakeConnector",
    "HelixConnector", "Kind", "Outcome", "PROFILES_DIR", "Profile", "ProfileError", "RealmConnector", "ReviewPoint",
    "RuleError", "Stage", "TierRules", "call", "compile_expr", "conformance_problems", "ladder_from_results",
    "list_profiles", "load_profile",
]
