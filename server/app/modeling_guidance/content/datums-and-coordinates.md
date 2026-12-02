---
id: datums-and-coordinates
title: Datums and coordinates
summary: Nexurgy coordinate and plane conventions, where anchors sit, datum references and how to choose an origin
applies_to: ops
source: SimpleCADAPI docs/skill/references/discipline/datums-and-coordinate-systems.md @ 0fd2e06 (Apache-2.0, adapted to Nexurgy conventions)
keywords: 基准, 坐标, 坐标系, 原点, 平面, 基准面, 锚点
---
# Datums and coordinates

Labels: **Kernel contract** is Nexurgy behavior (`app/cad/ops.py`, `app/cad/datums.py`, the modeling rules). **Modeling guidance** is a recommendation. Where this topic and the modeling rules disagree, the modeling rules win.

## Conventions

- **Kernel contract:** lengths in mm, angles in degrees, right-handed, world Z up. Op positions are absolute world coordinates.
- **Kernel contract:** plane names are `XY` (u = X, v = Y, normal +Z), `XZ` (u = X, v = Z, normal -Y) and `YZ` (u = Y, v = Z, normal +X). A workplane is `{origin, normal, x_dir}`.
- **Kernel contract:** a `cut` enters at its plane and goes against the plane normal. An extrude goes along the normal. `offset` moves the plane along its normal (XY with offset 10 starts at Z = 10).
- **Rule for new parts:** unless the request fixes the position, put the bottom face on Z = 0 and centre the part on the origin in X and Y. The top face is then at Z = height.

## Where anchors sit

- `box`: `at` is the centre of the bottom face. `cylinder`: `at` is the centre of the base circle and the cylinder extends along its `axis`. `hole`: `at` is the entry point on the face where drilling starts, and `direction` points into the material (default down, `[0, 0, -1]`).
- A linear hole pattern's `at` is the first hole, not the centre; a circular pattern's `at` is the centre of the circle with no hole there.
- Datum references name faces of earlier ops: box `top`, `bottom`, `front` (-Y), `back` (+Y), `left` (-X), `right` (+X); cylinder and revolve `top`, `bottom`, `axis`; extrude `start`, `end`; cut `entry`, `floor`. Written as `F-01.top`, optionally with `offset` and `flip`. A reference to an op or face that does not exist fails with `datum_missing`, and the error lists what is available.

## Choosing the origin

**Modeling guidance:** when the request names a functional datum (a mounting face, a bolt-circle centre, a symmetry axis, "origin at the centre of the bottom face"), use it, and state it. Cite the request's words and record the resulting envelope `min` only when the request fixes an absolute position. When it names none, use the new-part rule above.

For turned parts, use the axis the request names (often X for a shaft) as the revolve axis.

## Imported and template geometry

**Modeling guidance:** geometry you did not author (an imported STEP base, a template's output) has no assumed origin or orientation. Read its metrics and hole summary before placing features on it, and place new ops from measured values.

## Checks

- Features that should share an axis or plane do so in the numbers, not by eye.
- After moving a face, every feature on that face moves with it (a hole's entry Z follows the top face).
- Mating features in an assembly are checked after the placement is solved. See `assembly-positioning`.
