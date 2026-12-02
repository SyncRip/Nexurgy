---
id: feature-ordering
title: Feature ordering
summary: In what order to place bodies, cuts, shells, holes, patterns and fillets so a replay of the op list builds
applies_to: ops
source: SimpleCADAPI docs/skill/references/discipline/feature-ordering.md @ 0fd2e06 (Apache-2.0, adapted for Nexurgy ops)
keywords: 特征顺序, 建模顺序, 圆角, 倒角, 孔, 阵列, 抽壳, 切除, 型腔, 修改模型
---
# Feature ordering

Labels: **Kernel contract** is behavior of the CAD tool workers (`cad_engines/route_*.py`) and `app/cad/ops.py` at the time of writing. **Modeling guidance** is a recommendation that makes a build easier to repair; it is not enforced.

## How a build replays

- **Kernel contract:** the kernel replays the whole op list from scratch in list order on every build. The first op that fails stops the build; every later op is reported as skipped ("not built (an earlier op failed)"). A suppressed op is skipped and costs nothing.
- **Kernel contract:** the first body of a new part uses mode `new`; later bodies use `add`, `subtract` or `intersect`. `new` after the first body fails with `invalid_mode`; `subtract` or `intersect` before any body fails with `no_body`.
- **Kernel contract:** a hole, cut, shell, text, pattern, fillet or chamfer needs an existing body, otherwise `no_body`.
- Because a failure skips everything after it, put the riskiest ops late. The error then names one op and the earlier geometry is intact.

## Recommended first-pass order

**Modeling guidance:**

```text
base body
-> major additive bodies (bosses, ribs, flanges)
-> subtractive bodies and cuts (pockets, slots, windows)
-> shell (if the part is a hollow box or housing)
-> holes (including holes through walls the shell created)
-> patterns of features that have already been validated
-> fillets and chamfers last
```

Why: a fillet or chamfer is the most failure-prone op, and booleans change the topology a later edge selector sees. Fillets that sit before a shell can make the shell fail: the kernel's own `shell_failed` message advises moving fillets after the shell.

## Cutting tools

- **Kernel contract:** a `cut` op enters at its plane and goes against the plane normal. With `depth: null` it cuts through all material ahead; with a depth it leaves a flat floor. If the cut removes no material the build fails with `cut_missed` (also when a through cut points away from the part).
- **Kernel contract:** a `hole` that removes no material fails with `hole_missed`; a hole axis more than 87 degrees off the entry face's normal (almost parallel to the face) fails with `invalid_hole`. A through hole tool extends 1 mm beyond the part automatically.
- **Modeling guidance:** when you cut with a subtracted body (`box` or `cylinder` with mode `subtract`) rather than a `cut` or `hole`, make the tool longer than the wall it passes through so its end faces are not coplanar with the part's faces. Coplanar or tangent tool faces are a common cause of `boolean_failed`. Use `hole` for drilled, counterbored or countersunk holes so they show up in drawings and process plans.

## Fillets and chamfers

- **Kernel contract:** edges are chosen by `group` (`all`, `vertical`, `top`, `bottom`, `top_outer`, `bottom_outer`), optionally with `near` and `max_count` (`max_count` is ignored without `near`, with a warning). The selector is re-evaluated on every build, and a selector that matches nothing fails with `no_edges_selected`.
- **Kernel contract:** a radius or distance that does not fit the local geometry fails with `fillet_failed` or `chamfer_failed`; the kernel does not silently use a smaller value.
- **Modeling guidance:** pick the group by feature intent. `top_outer` rounds only the outline of the top face, not the rims of holes and pockets; `all` touches every edge and is the most likely to fail. Use `near` with `max_count` for a single edge. Keep the radius smaller than the thinnest wall the edge touches.
- **Modeling guidance:** place a fillet after every body and hole whose edges it touches, and do not add a feature afterwards that must cut through the rounded edge.

## Patterns

- **Kernel contract:** a `pattern` targets an earlier body, hole or cut op. Instance 0 is the target itself. Every copy must change the solid, otherwise `pattern_instance_missed` lists the copies that did nothing. A body with mode `intersect` cannot be patterned (`invalid_pattern_target`).
- **Modeling guidance:** get one instance right before repeating it. Check that the spacing times the count stays inside the part with a sensible edge distance (at least one hole diameter where possible). Hole ops have their own `pattern` field; use the `pattern` op for bodies and cuts.

## Modifying an existing model

**Kernel contract and prompt rule:** keep the ids, values and order of ops you were not asked to change; new ops take ids from the next free id; a deleted op's id is never reused. When a face moves, move the features that sit on it (for example a hole's entry Z follows the top face).
