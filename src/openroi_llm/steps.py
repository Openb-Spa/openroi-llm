"""The names a step's author imports (specs 003 and 005, Steps, version 2; ADR-025, ADR-030).

A step is an object of the operator's that the engine calls at a point of the
call path. This module holds what its methods receive and return, and nothing
else: these names are part of the steps contract.

- ``Pass``, ``Replace``, ``ReplaceEvents`` and ``Refuse``: what a step returns;
  ``Answer`` and ``AnswerEvents`` too, from ``before_call`` (spec 005).
- ``CallView``: the ``call`` every step of version 2 receives, with the call's
  id, its tenant, its route, whether it is a stream, and the scope.
- ``TenantContext``: who the call belongs to. ``authenticate`` returns one.
- ``Secret``: a credential. ``authenticate`` receives one; ``credentials`` and
  ``credentials_for`` return one.
- ``DeploymentView``: the chosen deployment, without any secret.
- ``Counters``: the disjoint usage counters ``after_call`` receives.
"""

from openroi_llm.core.secret import Secret
from openroi_llm.core.steps import (
    Answer,
    AnswerEvents,
    CallView,
    DeploymentView,
    Pass,
    Refuse,
    Replace,
    ReplaceEvents,
)
from openroi_llm.core.tenant import TenantContext
from openroi_llm.usage.counters import Counters

__all__ = [
    "Answer",
    "AnswerEvents",
    "CallView",
    "Counters",
    "DeploymentView",
    "Pass",
    "Refuse",
    "Replace",
    "ReplaceEvents",
    "Secret",
    "TenantContext",
]
