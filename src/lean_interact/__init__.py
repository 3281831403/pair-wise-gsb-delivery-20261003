from lean_interact.config import LeanREPLConfig
from lean_interact.interface import (
    Command,
    FileCommand,
    PickleEnvironment,
    PickleProofState,
    ProofStep,
    UnpickleEnvironment,
    UnpickleProofState,
)
from lean_interact.pool import LeanServerPool
from lean_interact.project import (
    GitProject,
    LeanRequire,
    LocalProject,
    TemporaryProject,
    TempRequireProject,
)
from lean_interact.server import AutoLeanServer, LeanServer
from lean_interact.sessioncache import PickleSessionCache, ReplaySessionCache

__all__ = [
    "LeanREPLConfig",
    "LeanServer",
    "AutoLeanServer",
    "LeanServerPool",
    "PickleSessionCache",
    "ReplaySessionCache",
    "LeanRequire",
    "GitProject",
    "LocalProject",
    "TemporaryProject",
    "TempRequireProject",
    "Command",
    "FileCommand",
    "ProofStep",
    "PickleEnvironment",
    "PickleProofState",
    "UnpickleEnvironment",
    "UnpickleProofState",
    "DualChannelSession",
    "PartitionCondition",
    "PredicateSpec",
    "LeanProofVerifier",
    "RecordingProofVerifier",
    "EvidenceVerificationReport",
    "context_panel",
    "render_panel",
    "save_evidence",
    "load_evidence",
    "verify_evidence",
    "run_demo",
]

_DUAL_CHANNEL_EXPORTS = {
    "DualChannelSession",
    "PartitionCondition",
    "PredicateSpec",
    "LeanProofVerifier",
    "RecordingProofVerifier",
    "EvidenceVerificationReport",
    "context_panel",
    "render_panel",
    "save_evidence",
    "load_evidence",
    "verify_evidence",
    "run_demo",
}


def __getattr__(name: str):
    if name in _DUAL_CHANNEL_EXPORTS:
        from lean_interact import dual_channel

        return getattr(dual_channel, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
