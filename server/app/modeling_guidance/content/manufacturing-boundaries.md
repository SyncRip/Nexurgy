---
id: manufacturing-boundaries
title: Manufacturing boundaries
summary: What geometry can and cannot conclude about manufacturing, and how to treat defaults and assumptions
applies_to: all
source: SimpleCADAPI docs/skill/references/discipline/manufacturing-boundaries.md @ 0fd2e06 (Apache-2.0, adapted; numeric defaults removed)
keywords: 制造, 加工, 单位, 默认值, 假设, 螺纹, 公差
---
# Manufacturing boundaries

Labels: **Kernel contract** is Nexurgy behavior. **Modeling guidance** is a recommendation. This topic gives no numeric defaults on purpose: where Nexurgy has a table (clearance holes for named screws, counterbores, standard fastener sizes) it is in the modeling rules the agent already has, and that table wins over anything written here.

## Units

**Kernel contract:** lengths are millimetres and angles are degrees. Inputs in other units are converted, the original text is cited as evidence, and the converted fields are recorded as derived values. If it is unclear which unit a number is in, ask.

## Defaults are assumptions, not conclusions

- When the user does not specify a non-critical detail (a fillet size when only "rounded" is said, where the part sits in the world), a default keeps the model reasonable. It is not a manufacturability, tolerance or certification conclusion.
- **Modeling guidance:** report every default you applied, as an assumption, so a reviewer sees it. A default applied silently is a future defect.
- Critical facts are never defaulted. A size, hole diameter, hole position, through-or-blind choice or feature depth that the request, the answers and the current model do not state is a question for the user.

## What geometry cannot tell you

A closed, valid, positive-volume solid says nothing about strength, fatigue, thermal behavior, vibration, tolerance compliance, surface finish, or whether a shop can make it. Do not claim any of these unless the corresponding analysis or review actually ran. Simplified representations (threads as plain cylinders, a gear as its blank, a purchased component as its envelope) must be labelled as simplifications with what they leave out.

## Manufacturing requirements that are not geometry

Material, tolerance, roughness, thread and treatment requirements are recorded as notes with the user's own words. They are kept or reported as not covered, never invented and never silently dropped.

## Synthetic and estimated data

Factory, rate, capacity and inventory data in Nexurgy are synthetic unless labelled otherwise. An estimate carries its estimated flag wherever it goes; do not present it as measured or real.
