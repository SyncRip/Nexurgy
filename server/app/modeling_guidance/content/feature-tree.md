---
id: feature-tree
title: Feature tree
summary: How the op list is Nexurgy's feature tree, with ids, labels, suppression and a stable order
applies_to: ops
source: SimpleCADAPI docs/skill/references/discipline/feature-tree-convention.md @ 0fd2e06 (Apache-2.0, heavily reduced; notebook-cell rules dropped)
keywords: 特征树, 特征, 编号, 标签, 抑制
---
# Feature tree

Labels: **Kernel contract** is Nexurgy behavior. **Modeling guidance** is a recommendation. The source convention describes a notebook of one feature per cell; Nexurgy has no notebooks, so only the idea carries over.

## The op list is the feature tree

- **Kernel contract:** a model revision is an optional imported base solid plus an ordered list of ops. The kernel replays the list from scratch, so the list is the only source of truth for the geometry.
- Each op has an id (`F-01`, `F-02`, ... with at least two digits; `F-00` is reserved for the imported base), a type, an optional short label, and a `suppressed` flag.
- **Kernel contract:** suppressing an op keeps it in the list but skips it in the build. Removing an op deletes it; its id is never reused.

## One feature per op

**Modeling guidance:**

- Each op is one step a person would name: a base body, a boss, a pocket, a hole group, a fillet. Give ops short labels that say that.
- Avoid one opaque body that contains several features. A failed op then names one feature, and an edit touches one place.
- Keep the order meaningful (see `feature-ordering`). Inserting an op means choosing the next free id, not renumbering.

## Stable identity

- **Kernel contract:** edits keep the ids, values and order of ops that were not asked to change. Identity of a feature is its id, not its position.
- Refer to a feature by its op id and by geometry (centre, radius, normal). Face and edge ids from a selection are valid only for the build they came from and never go into ops.
