from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..ai import limits
from ..ai.credentials import keyring
from ..ai.registry import config_status, select_config
from ..ai.providers.base import CONTROL_READS, ProviderError
from ..ai.providers.gemini_routing import gateway_base_url, openai_gateway_url
from ..cad import surface_profile, tool_registry
from ..config import get_settings
from ..db import get_db, pool_stats
from ..models import User
from ..security import current_user
from ..services import ai as ai_svc
from ..services import feature_flags as features
from ..services.revisions import KERNEL_LOCK

router = APIRouter(tags=["system"])


def _kernel_version() -> dict:
    try:
        from ..cad.race_build import KERNEL_VERSION  # imported lazily: OCP is slow to import

        return {"ok": True, "version": KERNEL_VERSION}
    except Exception as exc:  # pragma: no cover - reported to the UI instead of failing
        return {"ok": False, "error": str(exc)[:200]}


@router.get("/system/capabilities")
def capabilities(_: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """What is actually connected right now, so the UI can label unconfigured services."""
    s = get_settings()
    db_ok = db.scalar(text("select 1")) == 1
    providers: dict[str, dict] = {}
    configs = ai_svc.all_configs(db)
    # The same offline status as the model list and every real call (services/ai.py resolver): environment
    # references and encrypted direct keys alike.
    for cfg in configs:
        if not cfg.enabled:
            continue
        status = config_status(cfg)
        entry = providers.setdefault(cfg.provider, {"configs": 0, "with_key": 0, "ready": 0})
        entry["configs"] += 1
        entry["with_key"] += int(status.key_present)
        entry["ready"] += int(status.ready)
    ready_for = {}
    for purpose in ai_svc.CORE_PURPOSES:
        try:
            select_config(configs, purpose=purpose)
            ready_for[purpose] = True
        except ProviderError:
            ready_for[purpose] = False
    return {
        "features": features.effective_features(s),
        # C14: both database pools (in_use / waiters / max_hold_s / peak_in_use) and this process's control reads.
        "database": {"ok": db_ok, "pools": pool_stats(), "control_reads": dict(CONTROL_READS)},
        "storage": {"backend": s.storage_backend},
        "kernel": _kernel_version(),
        "ai": {"providers": providers, "ready_for": ready_for, "any_ready": any(ready_for.values()),
               # Whether direct API keys can be saved / used here (a master key is configured); never key ids.
               "direct_keys": {"available": keyring().available},
               # Whether the Gemini route's gateway (PARTROUTE_AI_GATEWAY_URL_GEMINI, else the legacy
               # PARTROUTE_AI_GATEWAY_URL) is usable for non-Google keys of gemini_openai_compatible configs, and whether
               # PARTROUTE_AI_GATEWAY_URL_OPENAI replaces the base_url of openai_compatible ones; never an address.
               "gateway": {"configured": gateway_base_url() is not None,
                           "openai_configured": openai_gateway_url() is not None}},
        "worker": {"inline": s.inline_worker, "threads": s.worker_threads},
        # Read-only wait / hold counters of the kernel lock of the process that answers (services/kernel_lock.py).
        "kernel_lock": KERNEL_LOCK.stats(),
        # S2: every entry's input limit and the context budgets (ai/limits.py); the frontend's maxLength reads these.
        "limits": limits.public(),
    }


@router.get("/cad/tools")
def cad_tools(_: User = Depends(current_user)) -> dict:
    """The CAD tool table (app/cad/tool_registry.catalog): each tool's label, availability from a real probe of its
    environment (cached until the environment changes), the reason when unavailable, versions and capabilities, plus
    the API process's own runtime profile."""
    return tool_registry.catalog()


@router.get("/capabilities/surface")
def surface_capabilities(_: User = Depends(current_user)) -> dict:
    """The surface capability profile ``sf-s1/1`` (cad/surface_profile.py): the curves, lofts, space sweeps, shells and
    checks this build supports with their limits, read from the code's constants; ``enabled`` is the ``surface``
    deployment flag. The web editor reads its ranges from here, the AI guidance and the docs from the same profile."""
    return surface_profile.profile(enabled=features.enabled("surface"))
