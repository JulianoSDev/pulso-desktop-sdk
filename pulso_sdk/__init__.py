"""A small, explicit-consent client for Pulso's native desktop protocol."""

from .broker import ProposalBroker
from .session import (
    Action,
    Approval,
    ApprovalError,
    CoreError,
    Observation,
    OutcomeUnknown,
    Proposal,
    SafeSession,
    Transport,
    Window,
)
from .simulator import Simulator

__version__ = "0.2.0a4"
__all__ = [
    "Action",
    "Approval",
    "ApprovalError",
    "CoreError",
    "Observation",
    "OutcomeUnknown",
    "Proposal",
    "ProposalBroker",
    "SafeSession",
    "Simulator",
    "Transport",
    "Window",
]
