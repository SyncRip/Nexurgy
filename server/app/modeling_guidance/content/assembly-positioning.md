---
id: assembly-positioning
title: Assembly positioning
summary: Expressing mating intent with datums and mates, strongest expression first, and verifying after the solve
applies_to: assembly
source: SimpleCADAPI docs/skill/references/discipline/assembly-positioning.md @ 0fd2e06 (Apache-2.0, adapted; connector and API material dropped)
keywords: 装配, 定位, 配合, 约束, 基准, 坐标系, 零件或装配
---
# Assembly positioning

Labels: **Kernel contract** is Nexurgy behavior in `app/cad/mates.py` and the assembly services. **Modeling guidance** is a recommendation. A single-part modeling request never builds an assembly.

## What the solver offers

- **Kernel contract:** a mate relates a datum on one instance to a datum on another. Datums are axes, planes or frames (named faces and holes of the parts). Mate kinds are `fixed`, `coaxial`, `planar`, `parallel`, `perpendicular`, `offset`, `angle` and `pattern_match`.
- **Kernel contract:** the solver works on placements of instances, not on the parts' own solids. Moving a part in an assembly changes only its placement.
- **Kernel contract:** a solve has a time budget and can be stopped. Its result says whether it converged and gives the largest residual per mate, so an unsolved or conflicting set is visible in the numbers.

## The intent ladder

From weakest to strongest expression, **modeling guidance**:

```text
raw numeric placement
-> placement tied to a named datum, offset or clearance
-> datums on the parts (the mating interface as data)
-> mates (coaxial, planar, offset, angle, pattern_match)
-> a fixed root plus a solved mate graph
```

Use the strongest expression the relationship really has. A lid seated on a base with a gasket gap is a mate with an offset, not a matrix.

## Choosing frames

- Put a datum on each mating interface of a part (a mounting face, a bolt-pattern centre, a shaft axis) when the part is built, so the mate refers to meaning rather than coordinates.
- A numeric offset should correspond to a stated clearance, thickness or contact. A constant that cannot be traced to one is the same defect as an unexplained magic number.
- Measure geometry you did not author (purchased or imported parts) before mating it; its origin and orientation are not assumed.

## Verification after the solve

- Flush faces measure flush, mated axes measure coaxial, offsets measure as specified, and repeated occurrences sit at their named positions. Look at the solver's residuals, not at a picture.
- If a mate set cannot close, fix the mate graph or the datum definition. Do not patch the solved placements.

## Part or assembly

**Modeling guidance:** separately manufactured, purchased or movable bodies belong in an assembly with mates. One fused body belongs in one part. Never leave several solids in a single part where an assembly was meant.
