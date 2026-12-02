---
id: validation-and-reporting
title: Validation and reporting
summary: What a successful build does and does not prove, how to check selections and dimensions, and how to report only the checks that ran
applies_to: ops
source: SimpleCADAPI docs/skill/references/discipline/geometric-validation.md @ 0fd2e06 (Apache-2.0, adapted; QL, replay and render material dropped)
keywords: 验证, 检查, 尺寸检查, 圆角, 倒角, 报告, 校验
---
# Validation and reporting

Labels: **Kernel contract** is checked by Nexurgy's kernel or server. **Modeling guidance** is how to use those checks.

## A valid solid is not the right solid

- **Kernel contract:** every committed op must leave a positive-volume, valid solid (`empty_result`, `invalid_solid`), and the final solid is validated again. The exported STEP is then measured by an independent checker against the requirements that came with the ops.
- That tells you the kernel built *a* solid and that the measured features match what was *stated*. It does not tell you that the right edge was rounded, that a feature sits where the user meant, or that the part works.
- **Modeling guidance:** a positive volume can hide a cancelled body, and a correct bounding box can hide one wrong face. Check the property that would be wrong if the thing were wrong, not the one that passes easily.

## Check each stated dimension

**Modeling guidance:** every dimension, position, hole count and through-or-blind choice the user gave should map to a requirement the checker can measure. Compute positions from the stated datum, do not read them off a picture. Verify equal spacing or angles on at least two units before trusting a pattern.

## Choosing fillet and chamfer edges

A fillet op that succeeds proves the kernel built a solid, not that the intended edges were chosen.

1. Pick the narrowest edge group that matches the intent (`top_outer`, `bottom_outer`, `vertical`), and add `near` with `max_count` when only one edge is meant. Avoid `all` unless every edge is meant.
2. Decide how many edges you expect, from the feature, before choosing the selector. Do not change the selector until the build passes.
3. Read the build's `edge_count` for the op (the kernel reports it in the feature record) and compare it with what you expected. A surprising count means the group is wrong.
4. Selectors are re-evaluated on every build and the topology changes after booleans, so a selector that worked before an earlier op changed may now match something else.

## Checks that depend on posture or path

**Modeling guidance:** a fit that has to be assembled by sliding or rotating a part in is proved by the swept envelope along that path, not by clearance in the final posture. A check body that also cuts material is design geometry, not verification geometry; say which role it plays. A failed check ends by changing the design, or by changing the check's definition with the user, never by weakening the check or removing the material that interferes.

## Visual concerns become measurable ones

A concern found by looking (a feature seems misplaced, the silhouette is off) is not closed by "looks better now". Turn it into a measurable condition (a position, distance or intersection), run that check, and report the number.

## Report only what ran

- State the checks that actually executed and their results. A check that was not run is reported as not run. Implying success without running a check is the worst reporting failure.
- A build that passed and a requirement check that passed are different statements; say which one you mean.
- Structural safety, fatigue, thermal behavior, vibration, tolerance compliance and regulatory fitness are never claimed from geometry alone. See `manufacturing-boundaries`.
