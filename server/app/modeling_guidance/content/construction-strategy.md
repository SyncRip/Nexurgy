---
id: construction-strategy
title: Construction strategy
summary: Choosing how to build a part before writing ops, part versus assembly, fastener envelopes and proportion checks
applies_to: ops
source: SimpleCADAPI docs/skill/references/discipline/mechanical-modeling.md @ 0fd2e06 (Apache-2.0, adapted; parameter, stdlib and SDK-call material dropped)
keywords: 建模策略, 构造方式, 拉伸, 旋转, 扫掠, 放样, 实体, 零件或装配, 紧固件, 包络, 比例
---
# Construction strategy

Labels: **Kernel contract** is Nexurgy behavior. **Modeling guidance** is a recommendation.

## Decide the construction first

**Modeling guidance:**

- Let the user's controlling dimensions appear directly as op values rather than derived ones. A part defined by one outline suits a profile op (`extrude`, `revolve`, `sweep`, `loft`); a block with features suits a base body with subtractive ops.
- Pick the origin and orientation from the functional datum (mounting face, mating interface, symmetry axis) when the request fixes it. See `datums-and-coordinates`.
- Build the part as a sequence of intentional ops, each one a named feature (give ops short labels). Then a failed build points at one op, and a change touches one obvious place. See `feature-ordering`.

## One part or an assembly

- **Kernel contract:** a modeling request builds ONE part. Several parts, or an assembly, are not one part: the answer is that assemblies are built by the assembly workflow. A part category (springs, gears, fasteners, bearings, purchased components) is never a reason to refuse one part.
- **Modeling guidance:** bodies that are manufactured separately, purchased, or movable are separate parts. Monolithic manufacturing intent is one fused solid. Never leave several separate solids where one labelled product was intended (the build reports `multiple_solids`; the CAD tool workers refuse it).

## Use templates for standard parts

**Kernel contract:** for a new part, a part template (for example a hex bolt, compression spring or split lock washer) expands into the first ops from the request's stated parameters. Prefer a template over rebuilding a standard part by hand, set only the parameters the request states, and add shoulders, bosses or cuts as extra ops. Threads stay plain cylinders at the nominal diameter, with the thread recorded as a note.

## Fastener envelopes come before geometry

**Modeling guidance:** when a part has fastened or mating features, derive the controlling minimums before modeling and treat them as inputs, not patches after a failure:

- Counterbore or countersink: head diameter, shaft and wall give the minimum land, minimum boss thickness and minimum edge distance.
- Insertion path: the envelope swept along the assembly motion sets the minimum offset between that path and neighboring material.
- The envelope that guarantees assemblability usually also has to cut the clearance. Design it as a cutting feature and check its result.

## Sanity-check proportions

**Modeling guidance:** compare the expected bounding box with the real-world object, wall thickness with overall size, and feature positions with edges and neighbours before generating. Order-of-magnitude and collision mistakes pass the validity checks and show up only at review.

## What this does not decide

A valid solid says nothing about strength, fit tolerance or manufacturability. See `manufacturing-boundaries`.
