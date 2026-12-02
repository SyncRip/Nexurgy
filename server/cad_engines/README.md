# CAD tools (unified complementary modeling, protocol 3)

Briefs: `docs/development/engineering-capabilities/unified-cad-modeling-2026-11-03/` and the native OCP kernel package
`docs/development/engineering-capabilities/native-ocp-kernel-2026-11-04/`. Four complementary tools run as **isolated
worker processes**, and each of them both creates parts and edits existing ones:

* `cadquery`: CadQuery 2.8.0 on `cadquery-ocp` 7.9.3.1.1
* `build123d`: build123d 0.12.0 on `cadquery-ocp-novtk` 7.9.3.1.1
* `ocp`: bare `cadquery-ocp-novtk` 7.9.3.1.1, the reference route of protocol 3 (every op, OCCT history face labels)
* `simplecadapi`: SimpleCADAPI 2.2.7 with its own statically linked OCCT 7.9.3; `cadquery-ocp-novtk` 7.9.3.1.1 for
  exchange only (env folder `scad`)

The API process is bare `cadquery-ocp-novtk` 7.9.3.1.1 (binding 7.9.3.1, OCCT 7.9.3) with no build123d, CadQuery or
SimpleCADAPI (`probe.EXPECTED["api"]`: any of them installed in the API env is a profile problem). Requirement checks,
STEP import / export, meshing, drawings, assemblies and face regions run on it through `app/cad/occ/`; every build runs
in a worker (section 3); it refuses to start on any other stack (`app/cad/runtime_profile.py`). The CAD tool policy
(`preferred_tool`, `allowed_tools`) is a separate setting from the AI provider / model.

## 1. Layout

| Path | What |
| --- | --- |
| `cad_engines/protocol.py` | Request/result contract, the protocol 3 op vocabulary (`nexurgy.cad-engine/3`, the only version: the API and every worker run this tree's code), failure `CODES`, `EXPECT_FAILED` and warnings (read it first) |
| `cad_engines/run.py` | Worker entry: `<env>/bin/python -I cad_engines/run.py <job_dir>`; `run.Build` owns the per-op loop on every route (COMMIT / CLEAN, SELECT / GROUP, `expect`, fillet phases, face labels, the failure prefix); modes heal / diagnose / inspect go to their module (section 2a) |
| `cad_engines/heal.py`, `diagnose.py`, `inspect_simplecadapi.py` | Modes heal (`ocp`), diagnose (`ocp`) and inspect (`simplecadapi`): `run_heal`, `run_diagnose`, `run_inspect` (section 2a) |
| `cad_engines/query.py` | OCP-only queries shared by the workers and the API planner: SELECT, GROUP (`group`), `require`, `outermost_planar`, `entry_normal`, `removes` / `adds`, `point_state`; one seam rule for SELECT and GROUP |
| `cad_engines/history.py` | Face labels of a result: `Tracker` (OCCT history, the `ocp` route) and `label_geometric` (the other routes); its face signature, matching, interior points, distances and offset pairs are also the API's (`app/cad/face_regions` wraps them) |
| `cad_engines/compose.py` | `hole` / `pattern` on every route and `shell` on the library routes, composed from the route's own primitives: the backoffs, flush entry, pieces, miss checks and codes, defined once |
| `cad_engines/occ_io.py` | OCP-only BREP/STEP read/write, the writable copy (`writable_copy`), streamed SHA-256 and self-measurement |
| `cad_engines/probe.py` | Runtime identity + target-profile rule (`profile_problems`, also used for the API process) + health: `python -I cad_engines/probe.py <tool>` |
| `cad_engines/ocp/__init__.py` | OCP-only shared blocks: `Made` / `Context` (route contract types), PLANE / LOOP / PROFILE helpers (`face`: a PROFILE's sketch face with its hole loops), `boolean` / `run_boolean` (`fuzzy`: non-destructive with a fuzzy value, heal H2) |
| `cad_engines/ocp/commit.py` | CLEAN and COMMIT (section 2), `prepare_base` (`input.prepare: "base"`), the tool-level `checked` |
| `cad_engines/ocp/sweeps.py` | `ocp` revolves, chain / space sweeps and the coil op |
| `cad_engines/ocp/coil.py`, `space_sweep.py` | OCP-only builders on protocol data, shared with the API's checker through the thin wrappers `app/cad/coil_occ.py` and `app/cad/space_sweep_occ.py` |
| `cad_engines/ocp/lofts.py`, `bounded_loft.py` | default / ordered lofts and the bounded_c1 loft on protocol sections (`app/cad/bounded_loft.py` keeps `bounded_sections` validation and a thin `make_bounded_loft` wrapper) |
| `cad_engines/ocp/text.py`, `shell.py` | `ocp` text (StdPrs_BRepFont glyphs) and shell (thick solid, per-face walls) |
| `cad_engines/ocp/surfaces.py` | `ocp` surface ops (11-05-surface-body-lifecycle): face (planar / analytic patch), surface_extrude / surface_revolve (MakePrism / MakeRevol of a wire), surface_loft (the loft builders without caps), fill (four G0 curves: the exact Coons patch, GeomFill_BSplineCurves; else BRepFill_Filling, G0 / G1), sew (+ solidify), remove_faces, thicken (BRepOffset thickening) |
| `cad_engines/ocp/features.py` | The material-change checks: `expect` (cut_missed) and `check_change` (text_missed) |
| `cad_engines/ocp/corners.py` | Heal H2 on straight edges between planar faces: the edge frame (`corner`), the largest fillet / chamfer value the faces beside them hold (`limit`, pre-check P-1) and the constructive blend tool (`tool`, strategy S9) |
| `cad_engines/route_cadquery.py` | The CadQuery 2.8 tool (shape API; edits cast the input to `cq.Shape`; booleans end with `Shape.clean`) |
| `cad_engines/route_build123d.py` | The build123d 0.12 tool (topology API; edits wrap the input as `Solid` / `Compound`; its own boolean clean) |
| `cad_engines/route_ocp.py` | The bare-OCP tool (imports neither build123d nor CadQuery); dispatches to `cad_engines/ocp/` and `compose` |
| `cad_engines/route_simplecadapi.py` | The SimpleCADAPI 2.2.7 tool: `simplecadapi.*_r*` calls in world coordinates; edits copy the input in with `verify.from_ocp`; `raw` is one cached `to_ocp` copy per body; it refuses what the library would build differently (corner chain sweeps, ordered / bounded_c1 lofts, space paths, coil, text, shell walls) |
| `cad_engines/envs/*.in`, `*.lock` | Exact environment inputs and hashed locks (macOS arm64, Linux x86_64) |
| `cad_engines/envs/NOTICE` | Third-party notice for the scad env (SimpleCADAPI, Apache-2.0) |
| `var/engine-envs/{b123d,cq,ocp,scad}` | Installed venvs (git-ignored locally; built into the API image from the Linux locks) |

Rebuild an environment exactly from its lock (`PY` = CPython 3.12, arm64 on macOS; the "Reset procedure" of
`server/README.md` rebuilds all four and the API env):

    uv venv var/engine-envs/ocp --python "$PY"
    uv pip sync --python var/engine-envs/ocp/bin/python cad_engines/envs/ocp.macos-arm64.lock

Each environment ships exactly one distribution that owns the `OCP` namespace (full for CadQuery, novtk otherwise);
`probe.py` refuses otherwise, and checks the wheel version (7.9.3.1.1), the binding's `OCP.__version__` (7.9.3.1 —
a different field) and the loaded OCCT libraries (7.9.3) separately. SimpleCADAPI links OCCT statically into
`simplecadapi._cpp._native`, which the shared-library check cannot see; the probe reports it as
`runtime.simplecadapi_occt = {version, native: {file: sha256}}` and requires 7.9.3 there too. Every route builds the
probe's health smoke box itself (`route.raw(route.shape(box))`).

## 2. Tool route modules (protocol 3)

`run.Build(route, part=None, job_dir)` runs the ops for every tool: per op it times the call, writes the trace entry,
tags a failure with the op id and its code (`protocol.CODES`), and keeps the named bodies (`mode` new/add/cut/common,
`boolean` with `keep_tool`). Per op: the route's builder, then **COMMIT** (`ocp/commit.py`; the rules of the retired
in-process kernel's `_as_part` + `_clean` + `_commit`):

* after every boolean (`combine`, `hole`, `pattern`, a closed `shell`, `text`): drop solids at or below MIN_VOLUME
  (none left: `empty_result`), then **CLEAN** = `ShapeUpgrade_UnifySameDomain(shape, True, True, True)` with
  `AllowInternalEdges(False)` and OCCT's default tolerances, its history merged into the op's (a CLEAN that raises
  keeps the shape: warning `clean_failed`). CLEAN runs on every route, so face / edge counts and later selections
  match across routes; a library's own clean that would differ is switched off or replaced (SimpleCADAPI
  `union_rsolid(clean=False, tol=0.0)`, `cut_rsolid(skip_non_intersecting=False)`);
* every op: volume at or below MIN_VOLUME is `empty_result`; an invalid body is repaired by `ShapeFix_Shape`
  (trace `fixed`, warning `solid_fixed`; still invalid: `invalid_solid`); several solids give the warning
  `multiple_solids` and the plan goes on (a later op may join them); the final part must be one valid solid, else
  `multiple_solids` / `invalid_solid` (`invalid_result`).
* surface bodies (a face outside every solid; `query.body_kind`, `query.free_faces`): a surface op's COMMIT has no
  volume rule (invalid: ShapeFix_Shape, warning `surface_fixed`, still invalid `invalid_surface`); the final rule
  judges the requested kind (`protocol.requested_kind`: the input's `body_kind` as the ops leave it, never the faces
  found): a solid is one valid solid with no face outside it, a surface a valid shape with one (`invalid_surface`
  otherwise); every written result carries that `body_kind` and `measured` adds `faces` / the shape's own `body_kind`
  (volume = its solids'); a solid op on a surface body is `unsupported` `needs_solid`; an edit input is a surface body
  only when its `body_kind` says so, on a tool whose CAPABILITIES `inputs` list `surface` (`ocp`).

SELECT (`near` included), GROUP (`all / vertical / top / bottom / *_outer`, near ties, `count`) and `require` are
queries, not construction: they run on the raw OCP shape through `query.py`, the same code the planner measures
counts and anchors with. A shape op's `expect` (`{"removes": "cut_missed"}`) is checked on the body before the
boolean (`ocp/features.expect`). Fillet / chamfer failures carry `details.phase` (selection / native_operation /
result_validation / commit). On a `modeling_failed` / `target_not_found` op whose body existed, the worker writes that
body as `prefix.brep` (`result.prefix`); the runner re-hashes it and keeps it on the attempt (`Attempt.prefix`).
Per-op records (`request.steps`: op ids; create / edit / heal): when COMMIT adopts a named op on body `part`, the worker
writes its body before (none for the first body), after, and a compound of its tool solids in order
(`step-<op>.{before,after,tools}.brep`; no tools file for fillet / chamfer / shell) and lists them in `result.steps`,
failed jobs included; the runner re-hashes them into `Attempt.steps` (a step whose files do not re-hash is dropped).
The API asks for the W3 ops (`feature_checks.feature_ops`) and turns the described attempt's records into
`BuildResult.trace`, which the save gate's W3 feature check reads.
Face labels (`result.faces`): method `history` on `ocp` (BRepTools_History of every maker, ShapeFix carried by
signature, the writable copy by `ModifiedShape`), `geometric` elsewhere (`history.label_geometric` over each op's tool
solids and `tools["F-00"]` = the edit input; `sub` is not derived). A label failure never fails a build (warning
`face_labels_lost`).

Each `route_*.py` supplies only its builders, on its own library's body type (`Body`); a builder may return the body
or an `ocp.Made(shape, history, boolean, subs, tools, extra)`, which every caller unwraps through `ocp.made` (the one
unwrap: a route call or a kernel API gets `made(x).shape` / `raw` of it, never the wrapper; a Made inside a Made or no
shape is `internal`):

    def body(part: TopoDS_Shape) -> Body                       # the exact input of an edit (or a COMMIT compound)
    def raw(b: Body) -> TopoDS_Shape                           # the body's OCP shape (queries, COMMIT, output)
    def shape(o: dict, api: list[str]) -> Body | Made          # one SHAPE_OPS op
    def combine(a: Body, mode: str, b: Body, api) -> Body | Made   # add | cut | common (code boolean_failed)
    def edge_op(kind: str, b: Body, edges: list[TopoDS_Edge], size: float, api) -> Body | Made   # fillet r / chamfer d
    def feature(o: dict, b: Body, ctx: ocp.Context, api) -> Made    # hole / pattern / text / shell
    labeller = history.Tracker                                 # optional (ocp): history face labels

and, for `compose` (hole / pattern / shell): `boolean(a, mode, tools, api, checked=False)` (ONE boolean of all tools,
raises on failure; a `Made` carries the OCCT history), `moved(b, rigid 3x4, api)` and `hollow(b, raw faces, t, api)`.
Profile faces with hole loops are the same sketch face on every route (outer face minus each hole face, cleaned;
not one valid region: `invalid_profile`).

* `run.Build.run` returns the final `part` as a raw OCP `TopoDS_Shape` and one trace entry per op:
  `{"op": id, "kind": op_kind, "api": ["build123d.Solid.extrude", ...], "ms": float, **extra}` where `api` lists the
  library calls that really built the op. A tool's trace names its own library's calls; a CadQuery, build123d or
  SimpleCADAPI op is never an OCP call relabelled. The untraced shared steps are queries and normalisation (SELECT /
  GROUP, `expect` and the miss checks, CLEAN / COMMIT, SimpleCADAPI's profile hole cut). A `pattern` entry adds
  `instances` (the copies it made + the target): the only record that a native pattern ran (`race_build` reads a
  pattern feature's `instances` from it, never from the layout).
* Raise `protocol.fail(code, msg, details)` (the category follows the code) or `PlanError("unsupported", msg)` for a
  variant the tool cannot build exactly with its own library; anything else that fails is `modeling_failed` with the
  op id.
* Module constant `CAPABILITIES = {"ops", "loops", "segments", "paths", "lofts", "selects", "holes", "shells",
  "inputs", "modes": ["create", "edit", ...], "notes"}` lists what the tool supports (`ocp` adds heal and diagnose,
  `simplecadapi` adds inspect); `app/cad/tool_registry.py` schedules
  on it through the probe (`plan_needs` tokens `op:`, `loop:`, `seg:`, `path:arc|segments|space`,
  `loft:ordered|bounded_c1`, `select:group`, `hole:flush`, `shell:walls`, `input:prepare|surface`, `mode:`; an
  edit whose input is a surface body needs `input:surface`).
* Semantics are fixed by `protocol.py` (world-frame, explicit planes/axes); never rely on a library's default
  workplane, alignment, orientation or "clean" behaviour. Chain sweeps use OCCT's corrected-Frenet law with
  right-corner transitions on every tool (CadQuery's `mode=Vector` is a fixed trihedron, not a binormal: not used).

Protocol 3 op vocabulary (exact JSON in `protocol.py`; semantics from research R1 of `11-04-ocp-protocol-coverage`):

| Kind | Ops |
| --- | --- |
| Shapes (`SHAPE_OPS`) | `box`, `prism` (PROFILE with inner loops; bent plates lower to a prism of their outline), `revolve` (`profile` (u axial, v radial) with arcs and holes), `loft` (`pairing` default / ordered, `interpolation` native / bounded_c1), `sweep` (`path`: line / arc `segments`, `space` exact curves + aux spine), `cylinder`, `cone`, `coil`; optional `expect` (a ModelSpec cut: `cut_missed`, and a raising boolean is then `cut_failed`) |
| Other (`OTHER_OPS`) | `fillet`, `chamfer` (SELECT or GROUP edges), `boolean` (`tool_body`, `keep_tool`), `require` |
| Features (`FEATURE_OPS`) | `hole` (entries with backoff, `flush`, counterbore, countersink), `pattern` (base shapes or a hole base with `backoffs_of`, rigid 3x4 copies), `text` (font file by SHA-256 in the job folder), `shell` (`open`, per-face `walls`) |
| Surface (`SURFACE_OPS`, `ocp` only) | shapes (mode new / add = one compound, no boolean): `face` (PROFILE on a plane, or an analytic `patch` cylinder / cone / sphere), `surface_extrude` / `surface_revolve` (a WIRE: a LOOP or an `open` chain), `surface_loft` (the loft's fields, no caps; bounded_c1 open), `fill` (closed chain of 3D curves, G0 / G1, `g0_error` / `g1_error`); edits: `sew` (`tolerance`, `solidify`), `remove_faces` (FACESEL `normal` / `near`), `thicken` (`side` normal / reverse / both, `join`) |

Tools that do not build an op or variant answer `unsupported` with the op id: CadQuery / build123d / SimpleCADAPI
leave out `coil`, `text`, `sweep.path.space`, ordered and bounded_c1 lofts, shell walls and every surface op; SimpleCADAPI also refuses
corner chain sweeps. SimpleCADAPI holds separated solids part-way through a plan as several library solids (as COMMIT
keeps a multi-solid compound); a union whose operands touch only along an edge or at a vertex is refused by the
library (`boolean_failed`).

## 2a. Modes heal / diagnose / inspect (package 3)

Exact JSON in `protocol.py` ("Modes heal / diagnose / inspect"); design: parent design 7 / 7A, child
`11-04-native-ocp-healing`, research R4 (heal strategies) and R6 (SimpleCADAPI inspect). `MODE_TOOLS`: heal and
diagnose run on `ocp` only, inspect on `simplecadapi` only; any other tool is `unsupported` with code
`unsupported_tool_mode`. The input of every mode is the exact file as read (BREP or STEP, any topology: an open shell
or an invalid solid is not refused); entities are `{kind: [1-based TopExp::MapShapes index, ...]}` of that file.

| Mode | Request (besides protocol, job_id, tool, mode, input) | Worker | Result |
| --- | --- | --- | --- |
| heal | `ops`: plan ops (edit rules) and at least one `shape_repair {id}` (H1) or `feature_repair {id, target: OP, strategy: H2_STRATEGIES key or null, findings}` (H2); `labels`: the input's face LABELs or null; `outputs` as an edit | `heal.run_heal(request, build)`: `build` is a `run.Build` of the input whose faces carry `labels` (`history.Tracker.seed`); ops in order. H1 on a copy: the stages that apply (sew free edges at the tolerance bound, solid from one closed shell, ShapeFix only when invalid, LimitTolerance(1e-7, 1e-4) above the bound, UnifySameDomain keeping every edge between faces of different labels), then the guard on the result: valid, one solid, volume, bbox, tolerance rule, surface deviation <= 0.01 mm; `shape_repair {id, body_kind: "surface"}` keeps a surface body: fix and tolerance only (no sew, solid, unify), the guard's solid count unchanged instead of one solid. H2 on the part (the prefix): pre-check (`ocp/corners.limit`: the value against the room beside the edges; the argument distance of an empty cut / common), the plain op, then limit_tolerance, unify_first, constructive (fillet / chamfer) or fuzzy 1e-6 / 1e-5 / 1e-4 non-destructive (shape / body booleans), a tolerance / boolean_argument finding names its strategy first; each attempt on a fresh copy, reviewed (one valid solid, tolerance rule; blends: selected edges blended, new faces at most one per selected edge plus one per shared vertex and within the setback, fillet radius, chamfer setback lines), its record noting faces of different ops it merged; results COMMITted once (H1 after its guard, H2 in the attempt's review) and adopted through `build.apply(o, committed, api, t0, tools, edges, extra)`; plan ops through `build.op`; the report is `build.heal` | an edit's result (COMMIT, final rule, `faces`, artifacts) plus `heal` {stages, attempts, precheck, accepted (every heal op committed), rejected_reason}; a rejection is ok false: H1 guard -> `invalid_result` / `heal_rejected`, H2 without a success -> the target op's own code |
| diagnose | `ops`: the candidate's plan; `labels`; `focus` {op, kind: fillet / boolean / shape / requirement, tool: REF of a boolean's other argument or null}; `outputs` [] | `diagnose.run_diagnose(request, shape, tool)` on the input and focus tool as read: BRepCheck_Analyzer per sub-shape, free edges (`query.free_edges`, as the H1 report counts them), ShapeAnalysis small faces / tolerances, edge lengths; a fillet focus re-runs the route's maker (`route_ocp.edge_op`) on the input and reads its faulty contours (ChFiDS status, edges) with `route_ocp.faults`, the one reader of that report (a failed fillet's error `details.faults` too); a boolean focus checks both arguments (BRepAlgoAPI_Check) and re-runs the boolean (BOPAlgo_BOP alerts, operand snapshots) | `findings`: every FINDING (frozen `diagnosis/1` fields, source `occt`; measured fields per kind in `diagnose.py`); op = the op that made all the finding's entities (face labels), else null with `measured.ops`; no part |
| inspect | `entities`, `renders` (views isometric / top / front / side, at most 4); `outputs` [] | `inspect_simplecadapi.run_inspect(request, shape, job_dir)` on the input read by OCP (`index_shape_rbrepmodel`); each named entity matched to a SimpleCADAPI id by centroid and size (unmatched, wires, shells: descriptor null) | `inspect` {summary (+ topology), descriptors, sections (x / y / z through the matched entities, scoped to their faces), renders}; each render PNG is also an artifact (format `png`, hashed by run.py) |

Every result echoes `mode` and has `heal`, `findings`, `inspect` (null outside their mode); `protocol.validate_result`
checks them before run.py writes `result.json` (a malformed section is `internal`). The finding vocabulary
(`SEVERITY_ORDER`, `FINDING_FIELDS`, `SOURCES`, `ENTITY_KINDS`, `MAX_RENDERS`) is the frozen one of
`validation/native-ocp/fixtures_diagnosis.py`; a test keeps them equal. Mode modules never import `run.py` (it runs
as `__main__`). API side: `engine_runner.run(tool, ops, mode=, input=, labels=, focus=, entities=, renders=)` sends
these requests (diagnose / inspect: no part outputs, their own timeouts) and returns `Attempt.heal` / `findings` /
`inspect` and `Attempt.renders` (view -> PNG, re-hashed); `app/cad/healing.py` and `app/cad/diagnosis.py` drive them.

## 3. API side

| Module | Responsibility |
| --- | --- |
| `app/cad/tool_registry.py` | Tool registry, environment paths, health (cached probe; one probe in flight per environment), capability table, `order()` per operation under the policy (preferred first where usable, allowed as a hard limit) |
| `app/cad/tool_policy.py` | `ToolPolicy(preferred_tool, allowed_tools)`, stored as its v2 snapshot |
| `app/cad/engine_runner.py` | Supervisor: job folder, process group, wall/RSS limits, cancel/policy polling, kill + cleanup, result validation (echo, mode sections, re-hash artifacts and inspect renders), attempt record; modes heal / diagnose / inspect (§2a) |
| `app/cad/engine_plan.py` | `lower(spec, units=, base_step=)`: ModelSpec -> create plan (an imported base -> an edit of its bytes); `refinement(parent, spec, parent_step, units=, base_step=)`: one parameter edit -> edit ops with anchors and declared scope |
| `app/cad/parameter_ledger.py` | Where each frozen requirement value comes from: explicit / derived / default / assumed |
| `app/services/engine_pipeline.py` | `RaceBuilder`, one modeling request: the race per LLM round, review and winner, H1 / H2 / H3 and diagnosis, the engine stage (create: publish the winner; modify: one reviewed H3 edit at a time from the parent's exact STEP); shared budget; U/D/F/C facts (below) |
| `app/cad/candidate_review.py` | Race review: readback (STEP vs the worker's BREP, one valid solid), requirement check of the exact STEP in the request's mode, pairwise `step_protocol.geometry_equivalence` groups, eligibility, the standard winner (D5) and the best useful candidate |
| `app/cad/race_build.py` | A race's candidate (or its failure) -> the `BuildResult` the LLM loop and the save path consume (errors per op, edge / boolean diagnostics on the `prefix`, metrics, features, holes, face regions, exports, the W3 ops' per-op records) |
| `app/cad/ocp_build.py` | A whole-spec build on `ocp` as a race of one (save, preview, restore, templates, imports, the authoring preflight, verification, edit planning): the same runner, review and `BuildResult` |
| `app/ai/race_decision.py` | Turbo: one AI decision among two or more eligible candidates (`{candidate, basis}`, server-validated, standard rule as recorded fallback) |

`engine_plan.lower` returns a `Plan` with `ops` (one v3 op per ModelSpec op), `needs`, `prepare` (`"base"` when an
imported base has several solids or an invalid one), `files` (job file name -> local file: a text op's font,
`font-<sha16><ext>`) and `warnings` (`font_substituted`, `max_count_ignored`); `engine_runner.run(..., prepare=,
files=)` sets `input.prepare` and links the files into the job folder, and a failed attempt keeps the worker's
`error.code` / `details` and its re-hashed `prefix`.

Every design is built by the CAD tool workers; the API never builds a design in-process. The LLM loop's
`build(spec)` callback is `RaceBuilder.build`: the spec is lowered and raced on every allowed, healthy, capable tool at
once (`engine_runner.race`: one thread per member, all inside one window of `race_window_s`, shortened only by the
root deadline less the reserve; a member waits for one of the process-wide `engine_max_parallel_jobs` worker slots,
the wait counting against the window; no early settle), each member writing the per-op records of the W3 ops. Every
`ok` candidate is read back and grouped by agreement; the `check(spec, reqs, mode)` callback first reviews every
candidate against those requirements in that mode and chooses the winner (standard: largest agreement group, then
tool preference, never finish time; a group of one is `single_source`; Turbo: `race_decision`, whose call ends before
the root deadline less the reserve, else no call and the standard rule), then checks the winner's re-export. With no
eligible candidate the round's feedback describes the best useful one; when no candidate reads back, the members'
failures (a result that did not read back is `invalid_result`), H2's outcome and the diagnosis. The engine stage
publishes the accepted winner (its stored re-export checked equivalent to the reviewed STEP). A modify request starts
from the parent revision's exact STEP and moves toward the requested design one reviewed edit at a time (one field of
one op, or one appended op, per edit; `engine_plan.refinement`, whose probe material is an `ocp` build of the ops
before the op, recorded as a tool job), each edit an H3 job on `ocp`; an edit without a confined plan, one H3 cannot
make, or edits that do not fit the candidate budget rebuild the design whole as its race winner. The final state is
checked equivalent to the race result the LLM loop checked and saved as its own exact shape, measured and exported
natively (`race_build.describe`), with the race result's feature records, holes and per-op records and its face
labels carried by signature. A race is one candidate round and each member, heal, diagnose or inspect process one tool
job (`tool_jobs` default 64). Stop kills every member; a policy change supersedes only the members it disallows (a late
result of a disallowed tool is discarded `policy_changed`); one read after the race drops that race's candidates of the
tools it disallows (discarded `policy_changed`); a choice it keeps stands (a Turbo decision too), a dropped one is made
again among the rest by the standard rule (the design races again under it when nothing eligible is left); a winner
other than the one the LLM loop checked publishes only when it is that geometry. A stop met in a build ends the LLM loop
(stop-class `ProviderError`). The save gate's W3 feature check reads the race result's per-op records (the winner's;
an H1 / H2 output's: its member's records for the ops before the job, the job's own after). A request that waits for a
person's answers keeps its record open (the resumed attempt carries it on) and ends only its live entry. The published
revision's conformance report is the requirement check of its stored re-export; its `kernel_version` is
`ocp-7.9.3/cad-engine-3` (the API's OCP and the worker protocol); the tools that made it are in the modeling record.

A routed result that would publish after Stop is discarded: the node fails `cancelled` and `op.result["engine"]` says
`cancelled`. A request the loop stops before it is fully conformant saves no revision; its best useful candidate is
kept (`record.best`, downloadable through `GET /ai/operations/{id}/engine/best.step`).

## 4. Records (JSON, `op.result["engine"]` and `revision.checks["engine"]`)

Records are v3 (`v: 3`); nothing reads earlier records (D8).

* `request`: `{"v": 3, "preferred_tool", "allowed_tools", "source": "project|node|default|migrated", "units", "requested_outputs", "budget", "spec_sha256", "requirements_sha256", "base_sha256", "parent", "planning"}`; `policy` (the v2 tool policy in force, after changes) and `policy_changes[]`
* `parameters`: the ParameterLedger
* `operations[]` (modify requests): `{"n", "kind": "create|edit", "purpose": "create|edit|rebuild", "source", "targets", "scope", "reason", "decisions": [], "attempts": [ids], "status": "accepted|failed", "candidate", "warnings"?}` (`warnings`: the create plan's, when any; an edit's attempts are its H3 job, a create / rebuild's the race winner's)
* `candidates[]`: `{"g", "operation", "attempt", "tool", "executor": "parent|worker|unchanged|heal", "step_sha256", "brep_sha256", "spec_sha256", "review": {"readback", "intended", "requirements": {status, passed, failed, unknown}, "regressed"}, "accepted"}`
* `attempts[]`: runner records `{"id", "tool", "kind", "status": "ok|failed|cancelled|superseded|timeout|crashed", "error", "runtime", "input_sha256", "output", "ms", "peak_rss_mb", "pid", "trace", "executor": "worker", "memory": {"required_mb", "available_mb", "total_mb", "reserve_mb", "cap_mb", "need_mb", "others_due_mb", "waited_s", "others_running", "reason"?}}` (the memory gate, AC08, always measured and recorded: a job starts only while the reserve `engine_memory_reserve_ratio` × total plus the profile's `engine_admission_memory_mb` is available, less `others_due_mb` — what the jobs already started are still due: each its `need_mb` (the profile's, unset: its RSS cap) less its resident memory, until it ends — a first job too, and its RSS cap stays within `cap_mb` = total less the reserve; below it the job waits while other engine jobs of this process run — neither in time: `timeout` `memory_wait`, no process — and with none running it is refused at once: `failed` `environment_unavailable` `resource_capacity`, no process; memory it cannot read (`reason` `memory_unreadable`, MB fields None) runs one job at a time; an edit plan's `ocp` build: `purpose` "edit planning: ...")
* `facts`: `{"useful", "timely_delivery", "fully_conformant", "timely_conformance", "t_useful_s", "t_conformant_s", "no_change_needed"}`; `best`; `tools_used`
* `acceptance`: `{"checks": {readback, requirements, equivalence, export}, "open", "stored_step_sha256", "final_step_sha256"}`
* `ledger`: `{"limits": {candidates, tool_jobs, seconds, first_useful_s, reserve_s}, "used": {candidates, tool_jobs, seconds}}`; `timeline[]`

Records v3 add `races[]`:
`{"n", "round", "spec_sha256", "members", "not_members": {tool: reason code}, "window_s", "window_reason":
"race_window_s|root_deadline|base_alone", "waited_s", "attempts": [ids], "candidates": [g], "groups": [[g]], "pairs",
"agreement_tolerance_mm", "winner": g|null, "rule": "standard|turbo_ai|turbo_single|turbo_fallback", "single_source",
"eligible": [g], "best_useful": g|null, "basis", "decision", "review": {"requirements_sha256", "mode"}}`. Race attempts
add `waited_s`, `finished_at`, `race`, `operation: null`, `executor: worker` and, where it applies, `discarded:
"policy_changed"` (a planner refusal's last-good-state job: `race: null`, `purpose`, `window_s`, `window_reason`).
A plan with an imported STEP base and no op for a worker races no member (`members: []`, `window_s: 0`,
`window_reason: "base_alone"`): its one attempt is the base itself, made in the API without a process (`tool: ocp`,
`kind: edit`, `pid: null`, `purpose`; no tool job), its STEP the base's own bytes (a base the worker fuses / fixes
first, `prepare: "base"`: the prepared part's export).
Candidates add `race` (and `discarded: "policy_changed"` when a later policy change dropped them); their `review` is
`candidate_review.Review.record()`. A published winner's
`acceptance.checks.equivalence` has `of: "stored_reexport"`; `ledger.used.candidates` counts races and
`ledger.used.tool_jobs` member processes.

Package 3 adds `heals[]` and `diagnoses[]` (and attempt `kind` heal / diagnose / inspect, with a `purpose`): shapes in
the worker-first child design "Records v3" (`.trellis/tasks/11-04-worker-first-generation/design.md`). A heal output is
a candidate with `executor: heal` and tool `ocp` (an H1 / H2 output also has `race`: a candidate of that round, not
another round); heal and diagnosis jobs count in `ledger.used.tool_jobs`. A modify request makes its edits with H3
(operation attempts are heal jobs, no tool choice; an H3 `heals[]` entry's `review` and `accepted` are its
candidate's review): the final state's `review.intended` (and `acceptance.checks.equivalence`) has `of:
"race_result"`. A failed `ocp` fillet's
`attempts[].error.details.faults` is `route_ocp.faults`' report (package 3: every faulty contour with its edges' 1-based
MapShapes indices, curves and ends, and every faulty vertex; before, at most 4 contours / vertices and the counts).

`timings` (task 11-19-modeling-speed-quick-wins, flag-free, record only): the request's `request-timings/1` summary
written by `ai_modeling.design()` at every end (`app/cad/timings.py`: this request's kernel-lock acquisitions / wait /
hold, the in-process stages, checks by origin with exact repeats, and worker / race / preview totals derived from
`attempts[]`, `races[]` and the preview references; `.trellis/spec/backend/long-cad-timeouts.md`). With `model_stage` on,
a `preview` reference adds `mesh_ms`. Nothing reads either key to decide anything; the workers never time a stage.

Failure categories: `input_invalid`, `unsupported`, `modeling_failed`, `requirements_unmet`, `exchange_infidelity`,
`environment_unavailable`, `timeout`, `crashed`, `cancelled`, `budget_exhausted`.

## 5. Settings

The workers are required (no setting turns them off; local development needs at least `var/engine-envs/ocp`).
`PARTROUTE_ENGINE_ENV_ROOT` (default `server/var/engine-envs`), `PARTROUTE_ENGINE_JOB_ROOT` (default a temp dir),
`PARTROUTE_ENGINE_JOB_TIMEOUT_S` (default 120: single-member `ocp` builds and heal jobs; a race member's timeout is the
rest of its window), `PARTROUTE_ENGINE_JOB_MEMORY_MB` (default 4096: the RSS that kills a job), `PARTROUTE_ENGINE_ADMISSION_MEMORY_MB`
(default unset: the free host memory a job waits for while other engine jobs run; unset = never waits), `PARTROUTE_RACE_WINDOW_S` (default 180, at least
180), `PARTROUTE_ENGINE_MAX_PARALLEL_JOBS` (default 8: worker processes at once in one API process, race members,
`ocp` builds and heal / diagnose / inspect jobs alike (`engine_runner.run(slot=True)`); a job with no slot before its
time ran out is `timeout` with category `environment_unavailable`, `slot_wait`). The retired
`PARTROUTE_FEATURE_ENGINE_ROUTES` and `PARTROUTE_FEATURE_WORKER_RACE` have no effect. Diagnosis (§2a): `PARTROUTE_DIAGNOSIS_HELPERS` (default `["simplecadapi"]`,
separate from `allowed_tools`; `[]` = none), `PARTROUTE_DIAGNOSE_TIMEOUT_S` (30), `PARTROUTE_INSPECT_TIMEOUT_S` (60),
`PARTROUTE_DIAGNOSIS_MAX_FINDINGS` (40), `PARTROUTE_DIAGNOSIS_MAX_RENDERS` (4), `PARTROUTE_DIAGNOSIS_MAX_TEXT_BYTES`
(8192); heal jobs use `PARTROUTE_ENGINE_JOB_TIMEOUT_S`.
