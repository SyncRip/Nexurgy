---
id: requirements-and-brief
title: Requirements and brief
summary: Turning a request or a drawing into stated facts, evidence precedence, when to ask and which assumptions to report
applies_to: all
source: SimpleCADAPI docs/skill/references/discipline/requirement-and-cad-brief.md @ 0fd2e06 (Apache-2.0, adapted to Nexurgy requirements and evidence)
keywords: 需求, 要求, 证据, 图纸, 工程图, 澄清, 提问, 假设
---
# Requirements and brief

Labels: **Kernel contract** is Nexurgy behavior (server validation and the independent checker). **Modeling guidance** is a recommendation. The modeling rules the agent already has are authoritative for the reply format and the evidence rules; this topic explains the reasoning.

## One brief, whatever the input

Prose, an image, a drawing and answers to questions all reduce to the same thing: the stated facts (units, dimensions, features, positions, through-or-blind choices, notes) that the checker can measure. The workflow does not change with the kind of input.

## Evidence precedence

- A dimensioned source beats the proportions of an image, always.
- Two dimensioned sources that disagree (the text says one value, a drawing another): flag the conflict to the user. Never pick silently.
- An image without dimensions is design intent, not a specification. If fit matters and no scale can be established, that is the one question worth asking.
- **Modeling guidance:** note whether the request is reproduction ("model exactly this") or inspiration ("something like this"). Reproduction raises the number of facts that must be verified.
- **Kernel contract:** every requirement cites its evidence. A number in a requirement must appear in its own cited evidence, or be listed as derived with the arithmetic from cited numbers. Through-or-blind must be stated, never derived.

## Ask or record

- **Kernel contract:** facts that fix the size of the part or the size, position or depth of a functional feature are critical. They come from the request, the answers or the current model. A missing critical fact is a question, not a default.
- Non-critical details may be chosen and listed as assumptions.
- **Modeling guidance:** batch the blocking questions into one set. A stream of small questions means defaults were not applied; a missing question on a fit-critical dimension means one was not asked.
- Record each load-bearing assumption with the features it determines. When review proves an assumption wrong, revisit every feature derived from it in place; a rebuild that re-encodes the same unchecked assumption repeats the rejection.

## Reading a technical drawing

**Modeling guidance:**

1. Title block and notes first: units, projection convention, revision.
2. Map each view to the model axes before taking numbers; trust the view labels and callouts, not layout conventions.
3. Section views are the source of truth for internal features: bores, counterbore and blind-hole depths, wall sections.
4. Every callout becomes a stated fact plus a check. Multiplicity (`4X`), `TYP.`, thread and counterbore callouts expand into features plus notes.
5. Never scale undimensioned geometry off the drawing. Derive it from stated dimensions, otherwise assume and report.
6. Cross-check across views. When views disagree, prefer the dimensioned view and flag the disagreement.

Success for a drawing-driven model: every drawing dimension is either verified by a measurement after the build, or explicitly reported as not verified.

## Brief quality gate

The brief is ready when it fixes: sources, units, coordinate convention, the stated dimensions, the feature list, positioning intent and what will be checked, and when every assumption it carries is one a reviewer would want to see.
