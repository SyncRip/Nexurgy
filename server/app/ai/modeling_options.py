"""Per-call options of the modeling build phase (P1 ``design.md`` §3, C1 ``design.md`` §4 and §12): one carrier for all.

Pure: no ``app.models``, no ``app.db``, no flag read at import. One name per option everywhere: the dataclass field, the
process flag ``feature_<name>`` (env ``PARTROUTE_FEATURE_<NAME>``), the benchmark variant key
(``evaluation.benchmark_files.VARIANTS``, pinned equal to :data:`OPTION_NAMES` by a test) and the
``evaluation.versions.prompt_versions()`` key.

Production reads the flags once per request (``services.ai_modeling.run_modeling``) or once per assembly definition
(``services.orchestration``) with :meth:`ModelingOptions.from_flags` and passes the value to ``design(options=)``;
``design()`` never reads a flag, so a process flag cannot leak into a benchmark run, whose options come from its variant
(:meth:`ModelingOptions.from_variant`). Every other caller of ``design()`` passes nothing and gets every option off,
which is today's behaviour byte for byte (P1 R2).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class ModelingOptions:
    base_facts: bool = False        # C1a: measured facts of a change's base STEP (C1 design §4)
    repair_feedback: bool = False   # P1: repair feedback block, measured progress, budget 4, worker faults
    prompt_cleanup: bool = False    # P1: new examples, pattern wording, one Turbo policy
    orientation: bool = False       # P1: product orientation convention
    repair_admission: bool = False  # speed quick wins A: repair admission from this run's measured model time (design §8)
    prompt_cache: bool = False      # speed quick wins PC: a per-root prompt_cache_key on Chat Completions (design §9.3)

    @classmethod
    def from_flags(cls) -> ModelingOptions:
        """The process flags of every option that has one, read once (one ``effective_features()`` snapshot)."""
        from ..config import effective_features

        features = effective_features()
        return cls(**{name: bool(features[name]) for name in FLAG_NAMES})  # type: ignore[literal-required]

    @classmethod
    def from_variant(cls, variant: Mapping[str, bool] | None) -> ModelingOptions:
        """A benchmark run's variant (``{name: true, ...}``; ``{}`` or None: every option off); an unknown name is a
        ``ValueError``, never silently ignored."""
        variant = dict(variant or {})
        if unknown := sorted(set(variant) - set(OPTION_NAMES)):
            raise ValueError(f"unknown modeling option: {', '.join(unknown)}")
        return cls(**{name: bool(value) for name, value in variant.items()})

    def variant(self) -> dict[str, bool]:
        """``{name: True}`` for every option that is on (in field order); ``{}`` when none is."""
        return {f.name: True for f in fields(self) if getattr(self, f.name)}


OPTION_NAMES: tuple[str, ...] = tuple(f.name for f in fields(ModelingOptions))

#: The options that have a process flag: every one (C1 step 4 added ``feature_base_facts``, task
#: 11-19-modeling-speed-quick-wins slice A ``feature_repair_admission`` and slice PC ``feature_prompt_cache``).
FLAG_NAMES: tuple[str, ...] = OPTION_NAMES
