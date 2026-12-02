---
id: failure-and-repair
title: Failure and repair
summary: Kernel build error codes with likely cause and the smallest repair, plus the repair loop and its anti-patterns
applies_to: ops
source: SimpleCADAPI docs/skill/references/discipline/failure-and-repair.md @ 0fd2e06 (Apache-2.0, adapted; table written from the kernel's error codes, which the CAD tool workers raise)
keywords: 建模失败, 修复, 错误码, 报错, 圆角, 倒角, 抽壳, 切除, 放样, 扫掠, 孔, 阵列
---
# Failure and repair

Labels: **Kernel contract** is what the CAD tool workers (`cad_engines/route_*.py`) raise. **Modeling guidance** is a repair heuristic to test against the actual failure; it is not an automatic rule.

## The repair loop

1. Read the failure: the error code, the op id and the message. Name what failed before changing anything.
2. Find the class in the table below.
3. Make the smallest responsible change to the ops or the parameters (the op that failed, or the one just before it).
4. Rebuild and re-run the dependent checks.
5. Report anything that stays risky or any deliberate deviation.

Never hide the symptom: do not delete the failing feature, shrink a stated dimension, or change a requirement to match what the ops happened to build. If the fix needs a fact only the user has, ask.

## Error codes

| Code | Likely cause | Repair |
| --- | --- | --- |
| `no_body` | An op that needs a body ran first, or a `subtract` or `intersect` came before any body | Put a body op (mode `new`) first |
| `invalid_mode` | Mode `new` used after the first body, or with an imported base | Use `add`, `subtract` or `intersect` |
| `empty_result` | An operation left no material (a subtracted body, cut or hole larger than the part), or the build has no body | Check sizes and the target; reduce the tool |
| `boolean_failed` | Kernel boolean failed: coplanar or tangent faces, or a degenerate tool | Extend the tool past the faces it passes through; avoid exact tangency; simplify the tool |
| `invalid_profile` | Profile is self-intersecting, open, or a hole loop splits the outline | Fix the points and arcs; keep holes inside the outline and apart |
| `invalid_workplane` | Plane, normal or x_dir cannot form a frame | Give a non-zero normal and an x_dir not parallel to it |
| `datum_missing` | A `ref` such as `F-01.top` names an op or face that does not exist (the error details list the available refs) | Use a listed datum or an explicit plane |
| `hole_failed` | The hole cut itself failed in the kernel | Check diameter, depth, counterbore and the entry point |
| `hole_missed` | The hole removes no material: entry point or direction is wrong, or off the part | Put `at` on the entry face and point `direction` into the material |
| `invalid_hole` | Countersink angle outside 0-180, or the hole axis is almost parallel to its entry face (more than 87 degrees off the face normal) | Fix the angle; check `at` and `direction` |
| `cut_missed` | The cut removes nothing, or a through cut points away from the part | Check plane, offset, `at` and that the cut goes against the plane normal |
| `cut_failed` | The cut boolean failed | As `boolean_failed`; simplify the profile |
| `shell_failed` | The part has several solids, the wall is too thick, or fillets before the shell block it | Use one solid, a thinner wall, fewer open faces; move fillets after the shell |
| `no_faces_selected` | A shell `open_faces` normal matches no outermost planar face | Use the outward normal of an existing planar face |
| `revolve_failed` | Section crosses the axis or is invalid | Keep the section on one side of the axis, radius at least 0 |
| `sweep_failed` | Section folds on a tight arc or the path is not tangent-continuous | Make arcs larger than the section; put an arc between straight segments |
| `loft_failed` | Sections twisted against each other or too different | Align section order and start points; check sections one pair at a time |
| `coil_failed` | Wire section too large for the coil or inconsistent pitch/length | Reduce wire size or raise pitch; give pitch or length, not both |
| `invalid_pattern_target` | Target is not an earlier body, hole or cut, or is an `intersect` body | Point at an earlier body, hole or cut op |
| `pattern_instance_missed` | Some copies change nothing (the error lists the instance numbers and positions) | Fix direction, spacing or count so every copy lands on material |
| `pattern_failed` | The pattern boolean failed | Reduce count or simplify the target |
| `no_edges_selected` | The fillet or chamfer edge group matches nothing | Choose a group that exists after the earlier ops; move the op later |
| `fillet_failed`, `chamfer_failed` | Size too large for the edges, or the result is invalid | Reduce the size, narrow the selection (`near` with `max_count`), move the op later |
| `invalid_transform_target` | Transform target is not a body op | Target a box, cylinder, extrude or other body op |
| `text_failed`, `text_missed`, `unsupported_font` | Lettering could not be built, floats off the part, or no installed font covers the text | Put the text on a planar face, check depth and position; name a supported font or leave it null |
| `base_import_failed`, `base_missing`, `base_hash_mismatch` | The imported STEP base cannot be read or does not match | Re-upload the STEP; the base cannot be edited |
| `invalid_solid` | The final or an intermediate solid fails the validity check | Simplify the last op; rebuild with well-separated features |
| `face_failed`, `surface_failed` | A face or open surface could not be built: outline not one closed loop, wire crossing itself, sections that do not match | Fix the outline, wire or sections; build the surface in smaller pieces |
| `fill_failed` | Boundary curves not in order end to end, or the patch misses them by more than 0.01 mm (G1: more than 1 degree) | Order the curves; split a strongly twisted boundary |
| `sew_failed` | Gaps wider than the tolerance; with `solidify`, the faces do not close one shell | Make neighbouring edges meet; never raise the tolerance beyond the stated gap |
| `thicken_failed` | Thickness too large for the surface curvature, or the body is not one face or shell | Reduce the thickness or change the side |
| `invalid_surface` | A surface result fails the validity check | Simplify the last surface op |
| `needs_solid` | A solid op (shape, hole, fillet, boolean) on a surface result | Sew it with `solidify` or thicken it first |
| `export_failed` | STEP or mesh export failed after a good build | Report; retry the build |
| `internal_error` | An unexpected kernel exception | Report with the op id; try a simpler variant of the op |

`multiple_solids` means the part now has separate solids. A part must be one solid: the CAD tool workers refuse such a part as a build error. If one part was intended, make the bodies touch or overlap with finite area; if they really are separate parts, that is an assembly.

## Classes in more detail

**Boolean failures.** Isolate the base and the tool, check that the tool really intersects the body, and remove accidental tangency or coincident end faces. After repeated failure reconsider the operation order rather than retrying the same cut harder.

**Fillet and chamfer.** A valid build only shows that the kernel made a solid, not that the right edges were chosen (see `validation-and-reporting`). Narrow the selection by feature intent instead of rounding everything at once.

**Loft, sweep, coil.** Add sections or segments one at a time to find the one that breaks. An absurd volume is already a failure signal. A section that is disconnected, or sections that change topology between stations, are reasons to split the construction.

**Wrong scale or box.** Unit mix-ups (inch versus mm), diameter versus radius, wrong extrusion direction, or a part not centred as assumed. Re-read the stated values and re-measure the critical extents.

**Missing feature.** Wrong add or subtract mode, a tool profile that does not intersect, a blind cut that is too shallow, or a later op that changed the topology an earlier selection relied on.

## Enumeration is not repair

Trying a list of radii, depths or selectors in turn until one builds is a symptom that a value is being guessed that should be derived. Derive it: radii from wall thickness or feature size, positions from the stated datum, counts from the feature intent. If a value truly cannot be derived, ask the user.

## Reporting a repair that did not work

Say what failed, what was tried, which result is still usable, which claims cannot be made, and the next change you would try.
