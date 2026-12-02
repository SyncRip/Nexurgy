"""PostgreSQL advisory-lock keys of the evaluation code, in one place so no key can collide.

Every ``hashtext(...)`` key in ``services/`` lies in the int4 range and ``feature_flags._ROLLOUT_LOCK`` is another literal;
the keys here are outside the int4 range. ``tests/test_eval_kinds.py`` iterates this module and fails when two constants
are equal, when one is inside the int4 range or when one equals the rollout lock, so a later slice adds its key here and
nowhere else.
"""

from __future__ import annotations

#: Model configurations, routing and evaluation settings are written under this one lock (``api/ai.py:_routing_lock``).
ROUTING_LOCK = 7264530030
#: Claim of an evaluation job: makes count-then-claim serial across processes (queue.claim).
EVAL_CLAIM_LOCK = 7264530031
#: The routing proposal check's try-lock (routing R4, ``services/routing_proposals.check``).
ROUTING_PROPOSALS_LOCK = 7264530032
#: 7264530033 stays reserved (E3 planned a run sweep; fixed runs became files, so it has no constant).
#: The hourly score export (scoring E4, design section 9): one pass at a time across processes.
SCORE_EXPORT_LOCK = 7264530034
#: Reviewer tests (scoring E5, design section 9.4): the sweep closes tests and enqueues automatic ones under it.
REVIEWER_TEST_LOCK = 7264530035
#: Expiry of evaluation details (scoring E6, design section 4): each transaction of the hourly pass and of the orphan pass.
DETAIL_EXPIRY_LOCK = 7264530036
