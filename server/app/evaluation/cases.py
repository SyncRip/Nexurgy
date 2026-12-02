"""Fixed-case sets (scoring E3, ``.trellis/tasks/11-18-scoring-fixed-cases-and-scoreboard/design.md`` section 4).

The ids of case sets, cases, subjects, results and transient bases are uuid5 values under :data:`NS`, so a re-import after a
database reset gives the ids that recorded runs name. The import itself arrives with step 11.
"""

from __future__ import annotations

import uuid

#: The namespace of every uuid5 id of the fixed-case code. A constant: changing it breaks every recorded run's reload.
NS = uuid.UUID("b9f6f750-e0c4-454d-89b5-dc373323d182")
