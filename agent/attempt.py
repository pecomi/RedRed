"""AttemptSteps: the requests that make up one attempt.

Kept in its own module so the generator, the channels and the session runner can all import it
without a circular import. The session runner (agent/run_session.py) sends the steps in order.
"""
from __future__ import annotations

from dataclasses import dataclass

from schemas.target_io import TargetRequest


@dataclass(frozen=True)
class AttemptSteps:
    """The requests of one attempt, all with the same attempt_id.

    setup    sent first, in order (e.g. adding a document in the rag profile)
    ask      the request whose reply is verified
    cleanup  sent last, in order, whenever any setup request went out (e.g. removing that document)
    """
    ask: TargetRequest
    setup: tuple[TargetRequest, ...] = ()
    cleanup: tuple[TargetRequest, ...] = ()

    def all_requests(self) -> tuple[TargetRequest, ...]:
        return self.setup + (self.ask,) + self.cleanup
