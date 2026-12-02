"""Versioned request/result contract between the API and the isolated CAD tool workers (stdlib only).

The API never hands a worker Python objects, pickles or pointers: it writes ``request.json`` into a fresh job
folder, starts the worker as its own process group, and reads ``result.json`` plus the artifact files back. The four
tools (CadQuery 2.8, build123d 0.12, bare OCP 7.9, SimpleCADAPI 2.2.7; one OCCT 7.9.3 kernel) execute the same op
vocabulary, so a plan means the same shape on every tool. All values are world-frame millimetres and degrees; the
API lowers ModelSpec conventions (``at``, sketch planes, hole direction, rotation order, inch input) exactly once
before a plan reaches any worker, so no library default can reinterpret them. Protocol 3 builds every ModelSpec op
with the in-process kernel's semantics (``app/cad/kernel.py`` at 4d4588c; research R1 of 11-04-ocp-protocol-coverage).

Request (``request.json``)::

    {"protocol": PROTOCOL, "job_id": str, "tool": TOOL,
     "mode": "create" | "edit" | "heal" | "diagnose" | "inspect",   # optional: derived from ``input`` (null: create,
                                                                    # else edit); see "Modes heal / diagnose / inspect"
     "ops": [OP, ...],
     "input": REF + {"prepare": "base" | null, "body_kind": "solid" | "surface"} | null,
              # create: null; every other mode: the exact part. edit: body "part" (one solid); prepare "base" (edit
              # only): an imported STEP base whose solids are fused (BRepAlgoAPI_Fuse, CLEAN twice, ShapeFix if
              # invalid: warning base_fixed, or base_invalid when still invalid), as the kernel loads a base.
              # body_kind (default "solid"; the parent revision's): "surface" is a surface body read as it is (edit:
              # a tool whose CAPABILITIES ``inputs`` list "surface"; heal: no one-solid rule before its first plan op);
              # never inferred from the input's faces (an imported base is a solid, faces beside it dropped)
     "outputs": ["brep", "step"],            # brep = same-OCCT handoff between tools, step = handoff to the API
                                             # (AP214); diagnose / inspect write no part: [] (or absent)
     "steps": [op id, ...]}                  # optional (create / edit / heal): ops of ``ops`` whose STEP records the
                                             # worker writes (the API's W3 feature checks read them)
    REF = {"path": str, "sha256": str, "format": "brep" | "step"}   a plain file of the job folder and its SHA-256

Result (``result.json``, written by the worker into its job folder; ``protocol`` echoes the request's)::

    {"protocol", "job_id", "tool", "mode", "ok": bool,
     "runtime": {...},                       # what the worker actually imported/linked (see probe.py)
     "artifacts": [{"format", "path", "sha256", "bytes"}],
     "trace": [{"op": id, "kind": str, "api": [str, ...], "ms": float, **extras}],   # library calls per op
              # extras: "edges" (fillet / chamfer count), "matched" (require), "fixed" (COMMIT ShapeFix ran),
              # "backoffs" (hole entries), "glyphs", "block", "glyph_area", "opened" (shell faces), "missed"
     "measured": {"solids": int, "valid": bool, "volume": float, "faces": int, "body_kind": str},   # self-report
                                             # (volume of its solids, the shape's own kind); the API re-checks
     "body_kind": null | "solid" | "surface",   # the requested kind (requested_kind) the written part was judged by
     "error": null | {"category": ERROR, "op": id | null, "code": CODE | null, "message": str, "details": {} | null},
              # CODE: the kernel's failure code (CODES); details per op, "phase" for fillet / chamfer
              # (selection | native_operation | result_validation | commit)
     "warnings": [{"op": id, "code": str, "details": {} | null}],   # solid_fixed, multiple_solids, clean_failed, ...
     "faces": null | {"method": "history" | "geometric",
                      "labels": [{"origin": id | null, "sub": str | null, "source": int | null}, ...]},
              # one label per face of the written part in TopExp::MapShapes(TopAbs_FACE) order; source = face index
              # of the edit input / prepared base it descends from
     "prefix": null | {"op": id, "body": name, "path": "prefix.brep", "sha256": str, "bytes": int, "faces": [LABEL]},
              # on a modeling_failed / target_not_found op whose body existed: that body after the previous COMMIT
     "steps": null | [STEP],                 # the request's ``steps`` the job committed, failed jobs included
     "heal": null | HEAL, "findings": null | [FINDING], "inspect": null | INSPECT}   # modes heal / diagnose / inspect
    STEP = {"op": id, "before": FILE | null, "after": FILE, "tools": FILE | null}
              one op on body "part" as COMMIT adopted it: the body before (null for the first body), after, and a
              compound of the op's tool solids in their order (a shape op's tool, hole pieces, pattern copies copy by
              copy; null for fillet / chamfer / shell); FILE = {"path", "sha256", "bytes"} of a BREP in the job folder

Ops. Every op has a unique ``id`` (create plans: the ModelSpec op id, one v3 op per ModelSpec op); shape ops build
into ``body`` (default ``"part"``) with ``mode``: ``new`` (body must not exist yet), ``add`` (fuse), ``cut`` or
``common``. Shapes:

    box       {"size": [dx, dy, dz], "origin": [x, y, z]}              min corner at origin
    prism     {"plane": PLANE, "profile": PROFILE, "height": h}        extrude +normal by h > 0
    revolve   {"axis": AXIS, "radial": D, "profile": PROFILE, "angle": deg}
              PROFILE in the half-plane: (u, v) -> axis.origin + u*axis.dir + v*radial (u axial, v radial >= 0; the
              ModelSpec order); turned right-handed about axis.dir by ``angle`` in (0, 360] (under 360 it sweeps
              ``radial`` towards axis.dir x radial)
    loft      {"sections": [{"plane": PLANE, "loop": LOOP}, ...], "ruled": bool,
               "pairing": "default" | "ordered", "interpolation": "native" | "bounded_c1"}   closed solid
              default: OCCT BRepOffsetAPI_ThruSections with its wire-compatibility check on (OCCT picks each closed
              section's origin and orientation, least twist, and equalises edge counts: the listed vertex order is
              not a correspondence). ordered: ThruSections with CheckCompatibility(False): every loop as stated (its
              start and edge order: polygon edges p_i -> p_i+1, segments in order, a circle starting at xdir and
              running counter-clockwise about normal), edge i of every section forms side face(s) side<i>of<n>;
              caps start / end
              | {"sections": [{"plane": PLANE, "pieces": [[PIECE, ...], ...]}, ...], "ruled": false,
                 "pairing": "ordered", "interpolation": "bounded_c1"}
              per section segment its spans in order; all section planes parallel and co-oriented (same xdir);
              stations s_i = (origin_i - origin_0) . normal_0, increasing. Patch (span i, segment e, piece j):
              Geom_BSplineSurface, u: the piece's poles / weights, knots [0, 1]; v: 4 poles p0 = P_i(a), p0 + h/3*n,
              p3 - h/3*n, p3 = P_i+1(b), knots [s_i, s_i+1], degree 3, the same weight per row; caps: planar faces on
              the VIso(s_0) / VIso(s_last) edges; sewn (tol 1e-7) into one closed shell -> solid
    PIECE     {"poles": [[u, v], ...], "weights": [w, ...]}       one Bezier span (degree = len(poles) - 1, 1..3)
    sweep     {"path": {"segments": [{"line": [P, Q]} | {"arc3": [P, M, Q]}, ...]}, "plane": PLANE, "profile": PROFILE}
              an open chain in order (each segment starts where the previous ended), the profile on ``plane``
              (origin = chain start, normal = start tangent); every loop swept by BRepOffsetAPI_MakePipeShell
              (corrected Frenet, right-corner transitions), the outer solid minus the inner ones (CLEAN)
              | {"path": {"space": {"curves": [{"line": [P, Q]} | {"bspline": BSPLINE3}, ...],
                                    "aux": {"params": [s, ...], "points": [P, ...]}}},
                 "plane": PLANE, "profile": {"outer": LOOP, "inner": []}}
              curves: the exact path in order (each starts where the previous ends; a Bezier is a one-span BSPLINE3,
              knots [0, 1], mults [n, n]); the section on ``plane`` (origin = path start, normal = start tangent,
              xdir = the frame law's u axis at s = 0); aux: the auxiliary spine through ``points`` at the arc lengths
              ``params`` (GeomAPI_Interpolate, cubic, not periodic, tol 1e-9) that turns the section: plane mode, no
              contact. Sides: the faces generated by section edge i are sub-label side<i>of<n>
    cylinder  {"axis": AXIS, "r": r, "length": L}                      from axis.origin along axis.dir
    cone      {"axis": AXIS, "r1": r, "r2": r, "length": L}            radius r1 at axis.origin, r2 at L along axis.dir
                                                                       (one radius may be 0: a pointed cone)
    coil      {"plane": PLANE, "radius": R, "centre": {"degree": n, "poles": [[u, v], ...], "knots": [t, ...],
               "mults": [m, ...]}, "section": {"plane": PLANE, "loop": LOOP}, "slab": {"length": L, "r": r} | null}
              the centre line is ``centre`` drawn in the (angle u [rad], height v [mm]) parameters of the cylinder of
              radius R on ``plane`` (axis = normal through origin, u from xdir, right-handed about the normal), made
              3D by BRepLib.BuildCurves3d (tol 1e-7, C1, max degree 14, max 2000 segments); ``section`` sits at the
              centre-line start (normal = tangent, xdir = the section's first axis U); swept in the Frenet frame;
              ``slab`` (closed_ground): the result is kept inside the cylinder of radius r, 0 <= height <= L

    Every shape op may carry ``expect``: {"removes": CODE} | {"adds": CODE}: before the boolean the tool must remove
    material from (common volume > MATERIAL_TOL) / add material to (tool volume minus common > MATERIAL_TOL) the body,
    else ``target_not_found`` with that code (a ModelSpec cut sends {"removes": "cut_missed"}); when that op's
    boolean then raises, the code is EXPECT_FAILED[CODE] (cut_missed -> cut_failed, the kernel's), else boolean_failed.

Feature ops (on an existing ``body``; one boolean of all their pieces, then CLEAN and COMMIT):

    hole      {"entries": [{"at": P, "dir": D, "length": L}, ...], "r": r,
               "counterbore": {"r": r, "depth": d} | null, "countersink": {"r": R, "h": h} | null,
               "backoff": b, "flush": bool}
              one entry per instance; each entry's tool starts b_e before ``at``: b_e = backoff, or (flush)
              backoff + r_max*sqrt(1 - c^2)/c with r_max = max(r, counterbore.r, countersink.r), c = |n . dir|,
              n = normal of the body face nearest to ``at`` (BRepExtrema distance, first face in TopExp order on
              ties) at the projection of ``at`` onto its surface; c < 0.05 -> invalid_hole. Pieces: bore cylinder
              (at - b_e*dir, dir) r, length L + b_e; counterbore cylinder same origin, its r, depth + b_e; countersink
              cone (at, dir) r1 = R, r2 = r, length h, and mouth cylinder (at - b_e*dir, dir) R, length b_e. Every
              entry must remove material from the body before the op, else hole_missed (details missed_instances =
              0-based entry indices, as the kernel's, missed_positions, instances); then ONE cut of all pieces
    pattern   {"mode": "add" | "cut", "base": [SHAPE, ...] | {"hole": HOLE, "backoffs_of": id | null},
               "copies": [[[r00, r01, r02, tx], [r10, r11, r12, ty], [r20, r21, r22, tz]], ...]}
              SHAPE: a shape op's fields (its ``op`` kind, no id / body / mode); HOLE: a hole op's fields. base = the
              target's tool at this point of the plan; a hole base with ``backoffs_of`` (an earlier hole op) reuses
              the per-entry backoffs that op measured, else measures on the current body. Each copy = every base
              piece moved by the rigid matrix (instances 1 .. n-1; the target op itself was instance 0). Every copy
              must change the body before the op, else pattern_instance_missed (details missed_instances = 1-based
              copy numbers, instances = n); then ONE fuse / cut of all pieces
    text      {"plane": PLANE, "string": str, "font": {"path": "font.ttc", "sha256": str, "index": int},
               "size": h, "depth": d, "backoff": b}
              StdPrs_BRepFont.Init(path, size h, face index); StdPrs_BRepTextBuilder.Perform(font, string, gp_Ax3(),
              Graphic3d_HTA_LEFT, Graphic3d_VTA_BOTTOM); the glyph faces (TopExp order, each once) are centred on the
              optimal box centre of the outline and placed so (x, y) maps to origin + x*xdir + y*(normal x xdir);
              raised (d > 0): each face extruded d*normal, fused; engraved (d < 0): the plane moved b along +normal,
              each face extruded -(|d| + b)*normal, cut; raised letters that form new solids, or a volume change below
              0.99*area*|d| - 1e-6 (area = sum of glyph face areas) -> text_missed (details expected_mm3,
              changed_mm3); ``font.path`` is a file of the job folder that must hash to ``sha256``, else
              invalid_request font_hash_mismatch
    shell     {"thickness": t, "open": [D, ...], "walls": [{"normal": D, "thickness": t}, ...]}
              the body must be one solid. Faces of a direction D: the planar faces whose outward normal at their
              centre of mass has n . D >= 1 - 1e-6, at the extreme level max(centre . D) within max(1e-4, 1e-7 * box
              diagonal); none -> no_faces_selected (details field "open[i]" | "walls[i]", normal D). walls empty:
              BRepOffsetAPI_MakeThickSolid.MakeThickSolidByJoin(solid, open faces, -t, 1e-4, BRepOffset_Skin,
              Intersection=True, SelfInter=False, GeomAbs_Intersection, RemoveIntEdges=True); walls given:
              BRepOffset_MakeOffset with SetOffsetOnFace(face, -t_i); a negative-volume result is reversed; no open
              face: the result is solid minus that offset (cut, CLEAN); valid with volume < before - 1e-7, else
              shell_failed. No CLEAN for an open shell

Other ops (on ``body``):

    fillet    {"edges": SELECT | GROUP, "r": r}
    chamfer   {"edges": SELECT | GROUP, "d": d}                        equal-distance chamfer
    boolean   {"mode": "add" | "cut" | "common", "tool_body": name, "keep_tool": bool}   tool consumed unless kept
    require   {"cylinder": {"axis": AXIS, "r": r}} | {"edges": SELECT} | {"inside": [P, ...]} | {"outside": [P, ...]}
              semantic anchor: the body must hold a cylindrical face of radius r (within ANCHOR_TOL) whose axis is
              parallel to axis.dir (angle within ANCHOR_TOL) with its location within ANCHOR_TOL of the given line,
              or exactly ``count`` edges matching SELECT, or every probe strictly inside / outside the material
              (classified with COINCIDE_TOL; a boundary point is neither); otherwise ``target_not_found``

    PLANE   {"origin": P, "normal": D, "xdir": D}        (u, v) = origin + u*xdir + v*(normal x xdir)
    AXIS    {"origin": P, "dir": D}
    PROFILE {"outer": LOOP, "inner": [LOOP, ...]}
    LOOP    {"circle": {"c": [u, v], "r": r}} | {"ellipse": {"c": [u, v], "a": a, "b": b}}  (a along xdir)
            | {"polygon": [[u, v], ...]}
            | {"segments": [{"line": [A, B]} | {"arc3": [A, M, B]} | {"bspline": BSPLINE}, ...]}  closed chain
    BSPLINE {"degree": n, "poles": [[u, v], ...], "weights": [w, ...], "knots": [k, ...], "mults": [m, ...]}
            knots/weights are dimensionless and are never unit-scaled; BSPLINE3: the same with [x, y, z] poles
    SELECT  {"line_dir": D | null, "within": [[x0, y0, z0], [x1, y1, z1]] | null, "count": n | null,
             "near": P | null, "max_count": n | null}
            edges (straight and parallel to line_dir, angle within ANCHOR_TOL either way, when given) whose ends and
            parameter midpoint lie in the box grown by COINCIDE_TOL (when given), then with ``near`` only the
            ``max_count`` (default 1) closest to P (distance to 1e-6, ties by the edge's arc-length midpoint, as the
            planning kernel's selector breaks them); with ``count`` exactly that many must match, else
            ``target_not_found``; without it at least one must match. Seam edges (closed on a face) and degenerated
            edges never match. Edit plans of a parent the planner measured always give ``count``.
    GROUP   {"group": "all" | "vertical" | "top" | "bottom" | "top_outer" | "bottom_outer", "near": P | null,
             "max_count": n | null, "count": n | null}        resolved by query.group on the body before the op:
            edges = every edge (TopExp order, each once) that is not degenerated and not a seam; vertical: GeomAbs_Line
            with |unit(end - start).z| > 1 - 1e-7; top / bottom: edges whose optimal box z extent <= tol (tol =
            max(1e-4, 1e-7 * the body's optimal box diagonal)), at the highest / lowest of their (zmin+zmax)/2 levels
            within tol; *_outer: of those, the edges of the outer wire of a planar face with |n.z| within 1e-7 of 1,
            n.z > 0 for top (< 0 bottom), centre z within tol of the level; near: the max_count (default 1) closest;
            none -> no_edges_selected; count given -> exactly that many

Surface ops (child 11-05-surface-body-lifecycle; ``ocp`` only, every other tool leaves them out of CAPABILITIES). A
body that holds a face outside every solid (a face, an open or closed shell, optionally with solids) is a surface
body. What the result must be is the request's (:func:`requested_kind`: the input's ``body_kind`` as its ops on body
"part" leave it), never read from the faces the result holds. Surface shapes build into ``body`` with mode ``new``
(the body must not exist) or ``add`` (joined to the body as more faces in one compound: no boolean, no sewing):

    face             {"plane": PLANE, "profile": PROFILE}       the planar sketch face of PROFILE (holes cut out, as
                                                                prism's), normal = plane normal
                     | {"patch": PATCH}                         a face on an analytic surface with its iso boundary
    surface_extrude  {"plane": PLANE, "wire": WIRE, "height": h}   BRepPrimAPI_MakePrism of the wire on ``plane`` along
                                                                +normal by h > 0: an open shell, no caps
    surface_revolve  {"axis": AXIS, "radial": D, "wire": WIRE, "angle": deg}   the wire in revolve's (u axial, v radial)
                                                                half-plane, BRepPrimAPI_MakeRevol about axis.dir: no caps
    surface_loft     the fields of ``loft`` (its rules too): ThruSections(isSolid false); bounded_c1: the side patches
                     of the bounded law sewn into one open shell. No caps; sub-labels side<i>of<n> as the loft's
    fill             {"boundary": [{"curve": CURVE3, "continuity": "G0" | "G1"}, ...]}   one face bounded by the curves
                     (a closed chain in order: each starts where the previous ended, the last ends where the first
                     starts). Four G0 curves: their exact bilinear Coons patch (GeomFill_BSplineCurves, stretch style;
                     straight sides give the hyperbolic paraboloid through the corners). Otherwise BRepFill_Filling with
                     each curve a bounding G0 constraint; G1 also tangent to the face of the body before the op that
                     holds the curve (an edge of it within FILL_G0_TOL; none: fill_failed).
                     trace g0_error (mm) / g1_error (rad); g0_error > FILL_G0_TOL or (any G1) g1_error > FILL_G1_TOL:
                     fill_failed
    PATCH   {"kind": "cylinder" | "cone" | "sphere", "plane": PLANE, "r": r, "half_angle": deg (cone, in (-90, 90),
             non-zero), "angles": [a0, a1], "span": [v0, v1]}   PLANE = the axis frame (normal = axis, xdir = angle 0);
             angles in degrees about the normal from xdir (a0 < a1 <= a0 + 360); span: heights along the normal
             (cylinder; cone: r is the radius at height 0) or latitudes in degrees within [-90, 90] (sphere)
    WIRE    LOOP | {"open": [SEG, ...]}    an open chain of LOOP segments in order (each starts where the previous ended)
    SEG     {"line": [A, B]} | {"arc3": [A, M, B]} | {"bspline": BSPLINE}
    CURVE3  {"line": [P, Q]} | {"bspline": BSPLINE3}            as a space path's curves

Surface edits (on an existing ``body``):

    sew           {"tolerance": t, "solidify": bool}   BRepBuilderAPI_Sewing(t) of every face of the body; trace faces,
                  free_edges, max_gap (the largest tolerance of the sewn result's edges, mm). solidify: the result must
                  be one closed shell (no free edge), made a solid by BRepBuilderAPI_MakeSolid + ShapeFix_Solid (outward,
                  volume > MIN_VOLUME), else sew_failed (details free_edges, shells)
    remove_faces  {"faces": [FACESEL, ...]}   every face of the body except the selected ones, sewn at the body's
                  largest tolerance (one face stays a face, connected faces a shell); nothing left: empty_result
    thicken       {"thickness": t, "side": "normal" | "reverse" | "both", "join": "arc" | "intersection"}   the body
                  (one face or one shell, no solid) as a solid: BRepOffset_MakeOffset in skin mode with thickening,
                  offset t along the face normal (normal), -t (reverse), or the -t/2 offset of the body thickened by t
                  (both); not one valid solid: thicken_failed
    FACESEL {"normal": D}   the outermost planar faces facing D (``query.outermost_planar``, shell's rule)
            | {"near": P}   the one face nearest P (BRepExtrema distance, the first in MapShapes order on ties)

A solid op (a shape, feature, fillet / chamfer or boolean op) on a body with a face outside every solid is
``unsupported`` code needs_solid: sew it with solidify, or thicken it, first. COMMIT of a surface op whose result holds
a face outside every solid: invalid -> ShapeFix_Shape (ShapeFix_Shell / ShapeFix_Face on its shells and faces; still
invalid -> invalid_surface, else warning surface_fixed); no volume rule (a valid face has none); any other result is
COMMITted as a solid. An edit's input is a surface body when its ``body_kind`` says so (CAPABILITIES ``inputs``
"surface"; a tool without it answers unsupported).

Kernel rules every route applies (``run.py`` with ``cad_engines/ocp/commit.py``, one implementation):
CLEAN = ShapeUpgrade_UnifySameDomain(s, True, True, True) + AllowInternalEdges(False) after every boolean (a shape op
on an existing body, ``boolean``, hole, pattern, text, the closed shell cut, a sweep's inner-loop cut; not after a
first body, fillet, chamfer or an open shell); COMMIT after every op that changes a body: boolean results keep the
solids above MIN_VOLUME (none -> empty_result), CLEAN, volume <= MIN_VOLUME -> empty_result, invalid ->
ShapeFix_Shape (still invalid -> invalid_solid, else warning solid_fixed), several solids -> warning multiple_solids
(the plan goes on; the final result must still be one valid solid: invalid_result multiple_solids / invalid_solid).
Final rule, by the requested kind (:func:`requested_kind`): a solid is one valid solid and no face outside it
(several solids: invalid_result multiple_solids, else invalid_solid); a surface is valid with a face outside every
solid (solids beside its faces allowed), else invalid_result invalid_surface. Every written result has ``body_kind``
(the requested kind; null when no part was written) and ``measured`` {"solids", "valid", "volume" (of its solids),
"faces", "body_kind" (the shape's own: ``query.body_kind``)}; STEP (AsIs) writes faces and open shells as a
shell-based surface model.

Tolerances: COINCIDE_TOL (mm) for coincidence and SELECT boxes; ANCHOR_TOL for anchor radii and axis distances (mm)
and for parallelism (an angle, rad). SELECT, GROUP and require are implemented once in Python (``query.py``, shared
by the workers and the API's planner, so the counts the planner measures are the counts a worker matches).
An edit starts with the input as body ``part``; it may build tool bodies but never replace ``part``. Only protocol 3
validates: the API and every worker run this tree's code (``tool_registry.command``), so no protocol 2 sender exists.

Modes heal / diagnose / inspect (parent design 7 / 7A, child ``11-04-native-ocp-healing``, research R4 / R6). Heal and
diagnose run on ``ocp`` only, inspect on ``simplecadapi`` only (MODE_TOOLS; any other tool: ``unsupported``, code
unsupported_tool_mode). Their input is the exact file as read, of any topology (an open shell, an invalid solid), never
reduced to one solid. ENTITIES = {ENTITY_KIND: [i, ...]}: 1-based TopExp::MapShapes indices of that exact file (a BREP
and its STEP export share the face order, not the edge order: R6). LABEL lists may omit ``sub`` / ``source``.

    heal      ops: plan ops (edit rules on body "part") and HEAL_OPS, at least one of them; "labels": [LABEL] | null
              (the input's faces in MapShapes order, as many as it has; null: none known)
              shape_repair    {"id", "op": "shape_repair", "body_kind"?: "solid" | "surface"}   H1 on "part": the
                              H1_STAGES that apply, guarded; body_kind "surface" (default "solid"): fix and
                              tolerance only (ShapeFix_Shell / ShapeFix_Face, no sewing, no solid, no unify), guarded
                              without the one-solid rule (the solid count must not change)
              feature_repair  {"id", "op": "feature_repair", "target": OP, "strategy": STRATEGY | null,
                               "findings": [FINDING] | null}
                              H2: build ``target`` (a fillet / chamfer, or a boolean: an op that fuses / cuts /
                              intersects with the existing "part") with its own values; strategy null: every
                              H2_STRATEGIES entry of the target's kind, in order; findings: the diagnosis H2 may use
              The input's faces start with ``labels`` (not F-00) and keep them through the history; "part" then goes
              through COMMIT, the final rule, ``faces`` and the artifacts exactly as an edit's. A rejected heal is
              ok false with ``heal`` saying why: an H1 that fails its guard is invalid_result heal_rejected, an H2
              without a success is the target op's own failure (fillet_failed, empty_result, ...)
    diagnose  ops: the candidate's plan (each op checked on its own fields, no body bookkeeping; only the focus op is
              run again); "labels" as for heal; "focus": {"op": id | null, "kind": FOCUS_KIND, "tool": REF | null}:
              fillet: op is a fillet / chamfer of ops; boolean: op is a boolean op of ops, ``tool`` its other argument
              (null: the worker builds it from the op); shape / requirement: op optional; tool only for boolean
    inspect   "entities": ENTITIES to describe and highlight, "renders": [VIEW, ...] (unique, at most MAX_RENDERS)

    HEAL    {"stages": [{"op": id, "name": H1_STAGE, "changed": bool, "before": STATS, "after": STATS}],
             "attempts": [{"op": id, "strategy": STRATEGY, "ok": bool, "reason": str | null,
                           "findings_used": [finding id, ...]}],
             "precheck": null | {"op": id, "kind": PRECHECK, "measured": float, "limit": float},
             "accepted": bool, "rejected_reason": null | [HEAL_REASON, ...]}      null exactly when accepted; an ok
             heal result is accepted. op: the heal op's id (stages) or the target's id (attempts, precheck)
    STATS   {"valid": bool, "solids": int, "faces": int, "free_edges": int, "volume": float,
             "bbox": [x0, y0, z0, x1, y1, z1], "max_tolerance": float}           the H1 guard's measures
    FINDING {"id": str, "source": SOURCE, "kind": K, "severity": SEVERITY_ORDER.index(K), "op": id | null,
             "entities": ENTITIES, "measured": {} | null, "expected": {} | null, "detail": str}
             ids unique in the job; entities index the input, except a boolean_argument finding whose
             measured["argument"] is "tool": those index focus.tool
    INSPECT {"summary": {}, "descriptors": [{"type": ENTITY_KIND, "index": i, "descriptor": {} | null}],
             "sections": [{}], "renders": [{"view": VIEW, "highlights": ENTITIES, "path", "sha256", "bytes"}]}
             descriptor null: the entity was not matched; each render is also an artifact of format "png"

The vocabulary (SEVERITY_ORDER, FINDING_FIELDS, SOURCES, ENTITY_KINDS, MAX_RENDERS) is the frozen one of
``validation/native-ocp/fixtures_diagnosis.py``; :func:`validate_result` checks a result's mode sections.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable

PROTOCOL = "nexurgy.cad-engine/3"
#: The complementary tools; CAPABILITIES of each route module say which ops it builds (SimpleCADAPI: env "scad").
TOOLS = ("cadquery", "build123d", "ocp", "simplecadapi")
SHAPE_OPS = ("box", "prism", "revolve", "loft", "sweep", "cylinder", "cone", "coil")
OTHER_OPS = ("fillet", "chamfer", "boolean", "require")
FEATURE_OPS = ("hole", "pattern", "text", "shell")
#: Surface bodies (11-05-surface-body-lifecycle): shapes build faces / open shells, edits change a body's faces.
SURFACE_SHAPES = ("face", "surface_extrude", "surface_revolve", "surface_loft", "fill")
SURFACE_EDITS = ("sew", "remove_faces", "thicken")
SURFACE_OPS = SURFACE_SHAPES + SURFACE_EDITS
ALL_OPS = SHAPE_OPS + OTHER_OPS + FEATURE_OPS + SURFACE_OPS
MODES = ("new", "add", "cut", "common")  # body modes of shape ops
SURFACE_MODES = ("new", "add")  # body modes of surface shapes (add: one compound, no boolean)
BODY_KINDS = ("solid", "surface")
PATCHES = ("cylinder", "cone", "sphere")
CONTINUITY = ("G0", "G1")
THICKEN_SIDES = ("normal", "reverse", "both")
JOINS = ("arc", "intersection")
FILL_G0_TOL = 0.01  # mm: a fill face's largest distance from its boundary curves (acceptance 2 linear tolerance)
FILL_G1_TOL = math.radians(1.0)  # rad: a G1 boundary's largest normal angle to its support face
REQUEST_MODES = ("create", "edit", "heal", "diagnose", "inspect")
#: The only tool of each mode that is not create / edit (heal always on ocp: design D2).
MODE_TOOLS = {"heal": "ocp", "diagnose": "ocp", "inspect": "simplecadapi"}
GROUPS = ("all", "vertical", "top", "bottom", "top_outer", "bottom_outer")
ERRORS = ("invalid_request", "unsupported", "target_not_found", "modeling_failed", "invalid_result", "internal")
#: Failure codes (the kernel's names) by category; ``invalid_solid`` is modeling_failed during an op and
#: invalid_result as the final rule.
CODES = {
    "target_not_found": ("hole_missed", "cut_missed", "pattern_instance_missed", "text_missed", "no_edges_selected",
                         "no_faces_selected"),
    "modeling_failed": ("invalid_profile", "boolean_failed", "empty_result", "invalid_solid", "invalid_hole",
                        "hole_failed", "cut_failed", "revolve_failed", "sweep_failed", "coil_failed", "loft_failed",
                        "space_sweep_failed", "shell_failed", "text_failed", "pattern_failed", "fillet_failed",
                        "chamfer_failed", "face_failed", "surface_failed", "fill_failed", "sew_failed",
                        "thicken_failed", "invalid_surface"),
    "invalid_result": ("multiple_solids", "invalid_solid", "heal_rejected", "invalid_surface"),
    "invalid_request": ("font_hash_mismatch",),
    "unsupported": ("unsupported_tool_mode", "needs_solid"),
}
# Heal (research R4 sections 6 / 7; frozen fixtures_heal.py H1 / H2).
HEAL_OPS = ("shape_repair", "feature_repair")
H1_STAGES = ("sew", "solid", "fix", "tolerance", "unify")
#: H2 strategy -> the target kind it repairs ("edge": fillet / chamfer, "boolean"); the order is the order of tries
H2_STRATEGIES = {"limit_tolerance": "edge", "unify_first": "edge", "constructive": "edge", "fuzzy": "boolean"}
PRECHECKS = ("infeasible_by_value", "empty_by_position")
#: why a heal is rejected: an H1 guard item, an open result, a precheck, or no H2 strategy succeeded
HEAL_REASONS = ("valid", "solids", "volume", "bbox", "tolerance", "surface", "labels", "not_closed", *PRECHECKS,
                "no_strategy")
STATS_FIELDS = ("valid", "solids", "faces", "free_edges", "volume", "bbox", "max_tolerance")
# Diagnosis: the frozen vocabulary of validation/native-ocp/fixtures_diagnosis.py (KINDS in SEVERITY_ORDER).
FOCUS_KINDS = ("fillet", "boolean", "shape", "requirement")
SEVERITY_ORDER = ("invalid_topology", "open_edges", "boolean_argument", "fillet_failure", "requirement", "tolerance",
                  "small_entity")
FINDING_FIELDS = ("id", "source", "kind", "severity", "op", "entities", "measured", "expected", "detail")
SOURCES = ("occt", "requirements", "simplecadapi")
ENTITY_KINDS = ("vertex", "edge", "wire", "face", "shell", "solid")
MAX_RENDERS = 4
#: inspect views: (elevation, azimuth) in degrees, SimpleCADAPI 2.2.7 ``inspect.brep.render.DEFAULT_VIEWS``
VIEWS = {"isometric": (28.0, -45.0), "top": (90.0, -90.0), "front": (0.0, -90.0), "side": (0.0, 0.0)}
#: The code of a raising boolean on a shape op whose ``expect`` names the miss code (the kernel's own op failure).
EXPECT_FAILED = {"cut_missed": "cut_failed"}
WARNINGS = ("solid_fixed", "multiple_solids", "clean_failed", "base_fixed", "base_invalid", "face_labels_lost",
            "surface_fixed")
COINCIDE_TOL = 1e-6
ANCHOR_TOL = 1e-4
MIN_VOLUME = 1e-9  # kernel MIN_VOLUME: solids at or below it are slivers; a body at or below it is empty
MATERIAL_TOL = 1e-6  # a tool removes / adds material when the changed volume exceeds this (mm^3)
_HEX64 = re.compile(r"[0-9a-f]{64}")


class PlanError(ValueError):
    def __init__(self, category: str, message: str, op: str | None = None, code: str | None = None,
                 details: dict | None = None):
        super().__init__(message)
        self.category, self.op, self.code, self.details = category, op, code, details


def fail(code: str, message: str, details: dict | None = None, category: str | None = None) -> PlanError:
    """The PlanError of a kernel failure ``code`` (CODES); its category is the first listing the code unless given."""
    cat = category or next(c for c, codes in CODES.items() if code in codes)
    return PlanError(cat, message, code=code, details=details)


def _bad(message: str, op: str | None) -> PlanError:
    return PlanError("invalid_request", message, op)


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _vec(v, n: int, what: str, op: str | None) -> list[float]:
    if not (isinstance(v, list) and len(v) == n and all(_num(x) for x in v)):
        raise _bad(f"{what} must be {n} finite numbers", op)
    return [float(x) for x in v]


def _unit(v, what: str, op: str | None) -> list[float]:
    v = _vec(v, 3, what, op)
    n = math.sqrt(sum(x * x for x in v))
    if n < 1e-9:
        raise _bad(f"{what} is a zero vector", op)
    return [x / n for x in v]


def _pos(x, what: str, op: str | None) -> float:
    if not (_num(x) and x > 0):
        raise _bad(f"{what} must be > 0", op)
    return float(x)


def _nonneg(x, what: str, op: str | None) -> float:
    if not (_num(x) and x >= 0):
        raise _bad(f"{what} must be >= 0", op)
    return float(x)


def _count(x, what: str, op: str | None, optional: bool = True) -> None:
    if (x is not None or not optional) and not (isinstance(x, int) and not isinstance(x, bool) and x >= 1):
        raise _bad(f"{what} must be an integer >= 1", op)


def _obj(x, what: str, op: str | None) -> dict:
    if not isinstance(x, dict):
        raise _bad(f"{what} must be an object", op)
    return x


def _list(x, what: str, op: str | None, least: int = 1) -> list:
    if not (isinstance(x, list) and len(x) >= least):
        raise _bad(f"{what} must be a list of at least {least}", op)
    return x


def _file(name, what: str, op: str | None) -> None:
    if not (isinstance(name, str) and name not in ("", ".", "..") and "/" not in name and "\\" not in name):
        raise _bad(f"{what} must be a plain file name in the job folder", op)


def _plane(p, op) -> tuple[list[float], list[float], list[float]]:
    """(origin, unit normal, unit xdir) of a PLANE."""
    p = _obj(p, "plane", op)
    n, x = _unit(p.get("normal"), "plane.normal", op), _unit(p.get("xdir"), "plane.xdir", op)
    if abs(sum(a * b for a, b in zip(n, x))) > 1e-6:
        raise _bad("plane.xdir must be perpendicular to plane.normal", op)
    return _vec(p.get("origin"), 3, "plane.origin", op), n, x


def _axis(a, op) -> list[float]:
    a = _obj(a, "axis", op)
    _vec(a.get("origin"), 3, "axis.origin", op)
    return _unit(a.get("dir"), "axis.dir", op)


def _bspline(b, op, dim: int = 2, rational: bool = True) -> list[list[float]]:
    """Validate a BSPLINE (``dim`` 3: BSPLINE3; not ``rational``: no weights) and return its poles."""
    b = _obj(b, "bspline", op)
    deg = b.get("degree")
    poles, knots, mults = b.get("poles"), b.get("knots"), b.get("mults")
    if not (isinstance(deg, int) and 1 <= deg <= 8 and isinstance(poles, list) and len(poles) >= deg + 1):
        raise _bad("bspline needs degree 1..8 and at least degree+1 poles", op)
    pts = [_vec(p, dim, "bspline pole", op) for p in poles]
    weights = b.get("weights")
    if rational and not (isinstance(weights, list) and len(weights) == len(poles) and all(_pos(w, "weight", op) for w in weights)):
        raise _bad("bspline weights must be one positive number per pole", op)
    if not rational and weights is not None:
        raise _bad("this curve is not rational: no weights", op)
    if not (isinstance(knots, list) and isinstance(mults, list) and len(knots) == len(mults) >= 2):
        raise _bad("bspline knots and mults must be equal-length lists", op)
    if any(not (isinstance(m, int) and m >= 1) for m in mults) or sum(mults) != len(poles) + deg + 1:
        raise _bad("bspline sum(mults) must equal len(poles) + degree + 1", op)
    if not all(_num(k) for k in knots) or any(b2 <= a2 for a2, b2 in zip(knots, knots[1:])):
        raise _bad("bspline knots must be strictly increasing", op)
    return pts


def _clamped_ends(b: dict, pts: list) -> tuple | None:
    """End points of a B-spline whose end knots are clamped (they are its first / last poles), else None."""
    return (pts[0], pts[-1]) if b["mults"][0] == b["mults"][-1] == b["degree"] + 1 else None


def _chain(ends: list, op: str, what: str) -> None:
    """Consecutive (start, end) pairs (None: unknown) must meet within COINCIDE_TOL."""
    for a, b in zip(ends, ends[1:]):
        if a is not None and b is not None and math.dist(a[1], b[0]) > COINCIDE_TOL:
            raise _bad(f"{what} must form one chain in order", op)


def _loop(lp, op) -> list[list[float]]:
    """Validate a LOOP and return points that bound it (vertices, segment points, poles, circle / ellipse extremes)."""
    if not (isinstance(lp, dict) and len(lp) == 1):
        raise _bad("loop must have exactly one of circle/ellipse/polygon/segments", op)
    (kind, v), = lp.items()
    if kind in ("circle", "ellipse"):
        v = _obj(v, kind, op)
        c = _vec(v.get("c"), 2, f"{kind}.c", op)
        a = _pos(v.get("r" if kind == "circle" else "a"), f"{kind} size", op)
        b = a if kind == "circle" else _pos(v.get("b"), "ellipse.b", op)
        return [[c[0] - a, c[1]], [c[0] + a, c[1]], [c[0], c[1] - b], [c[0], c[1] + b]]
    if kind == "polygon":
        return [_vec(p, 2, "polygon point", op) for p in _list(v, "polygon", op, 3)]
    if kind != "segments":
        raise _bad(f"unknown loop kind {kind!r}", op)
    ends, pts = _segments(v, op)
    for (_, b), (a, _) in zip(ends, ends[1:] + ends[:1]):
        if math.dist(a, b) > COINCIDE_TOL:
            raise _bad("segments must form one closed chain in order", op)
    return pts


def _segments(v, op) -> tuple[list, list]:
    """SEG list: each segment's (start, end) and every point that bounds it."""
    ends, pts = [], []
    for s in _list(v, "segments", op):
        if not (isinstance(s, dict) and len(s) == 1):
            raise _bad("segment must be one of line/arc3/bspline", op)
        (sk, sv), = s.items()
        if sk in ("line", "arc3") and isinstance(sv, list) and len(sv) == (2 if sk == "line" else 3):
            sp = [_vec(p, 2, f"{sk} point", op) for p in sv]
        elif sk == "bspline":
            sp = _bspline(sv, op)
        else:
            raise _bad(f"bad segment {sk!r}", op)
        ends.append((sp[0], sp[-1]))
        pts += sp
    return ends, pts


def _wire(w, op) -> list[list[float]]:
    """A WIRE: a LOOP, or {"open": [SEG, ...]} (a chain in order); its bounding points."""
    if isinstance(w, dict) and set(w) == {"open"}:
        ends, pts = _segments(w["open"], op)
        _chain(ends, op, "open wire segments")
        return pts
    return _loop(w, op)


def _profile(p, op) -> list[list[float]]:
    p = _obj(p, "profile", op)
    if "outer" not in p:
        raise _bad("profile needs an outer loop", op)
    pts = _loop(p["outer"], op)
    for lp in p.get("inner") or []:
        pts += _loop(lp, op)
    return pts


def _select(s, op, counted: bool = False) -> None:
    """A SELECT or (key ``group``) a GROUP; ``counted``: ``count`` is required."""
    s = _obj(s, "edge selection", op)
    _count(s.get("count"), "edge selection count", op, optional=not counted)
    _count(s.get("max_count"), "max_count", op)
    if s.get("near") is not None:
        _vec(s["near"], 3, "near", op)
    if "group" in s:
        if s["group"] not in GROUPS or set(s) - {"group", "near", "max_count", "count"}:
            raise _bad(f"edge group must be one of {GROUPS} with near / max_count / count only", op)
        return
    if s.get("line_dir") is not None:
        _unit(s["line_dir"], "line_dir", op)
    if s.get("within") is not None:
        w = s["within"]
        if not (isinstance(w, list) and len(w) == 2):
            raise _bad("within must be [min, max]", op)
        lo, hi = _vec(w[0], 3, "within.min", op), _vec(w[1], 3, "within.max", op)
        if any(a > b for a, b in zip(lo, hi)):
            raise _bad("within.min must not exceed within.max", op)


# Shape ops: each rule validates the op's own fields (shared by shape ops and pattern base SHAPEs).


def _box(o, op):
    for x in _vec(o.get("size"), 3, "size", op):
        _pos(x, "size", op)
    _vec(o.get("origin"), 3, "origin", op)


def _prism(o, op):
    _plane(o.get("plane"), op), _profile(o.get("profile"), op), _pos(o.get("height"), "height", op)


def _revolve(o, op):
    ax = _axis(o.get("axis"), op)
    rad = _unit(o.get("radial"), "radial", op)
    if abs(sum(a * b for a, b in zip(rad, ax))) > 1e-6:
        raise _bad("radial must be perpendicular to the axis", op)
    if min(p[1] for p in _profile(o.get("profile"), op)) < -COINCIDE_TOL:
        raise _bad("revolve profile needs v (radial) >= 0", op)
    if not (_num(o.get("angle")) and 0 < o["angle"] <= 360):
        raise _bad("revolve angle must be in (0, 360]", op)


def _bounded(secs: list, op: str) -> None:
    """bounded_c1 sections: identical piece structure and weights, parallel co-oriented planes, increasing stations."""
    ref, last = None, 0.0
    for s in secs:
        origin, n, x = _plane(s.get("plane"), op)
        segs = _list(s.get("pieces"), "bounded_c1 section pieces", op)
        shape = []
        for seg in segs:
            row = []
            for pc in _list(seg, "segment pieces", op):
                pc = _obj(pc, "piece", op)
                poles, w = _list(pc.get("poles"), "piece poles", op, 2), pc.get("weights")
                if len(poles) > 4 or not (isinstance(w, list) and len(w) == len(poles)):
                    raise _bad("a piece has 2..4 poles (degree 1..3) and one weight per pole", op)
                for p in poles:
                    _vec(p, 2, "piece pole", op)
                row.append(tuple(_pos(v, "piece weight", op) for v in w))
            shape.append(row)
        if ref is None:
            ref = (shape, origin, n, x)
            continue
        if shape != ref[0]:
            raise _bad("bounded_c1 sections need the same segments, pieces, degrees and weights", op)
        if math.dist(n, ref[2]) > 1e-9 or math.dist(x, ref[3]) > 1e-9:
            raise _bad("bounded_c1 section planes must be parallel and co-oriented with the same xdir", op)
        station = sum((a - b) * c for a, b, c in zip(origin, ref[1], ref[2]))
        if station <= last + COINCIDE_TOL:
            raise _bad("bounded_c1 stations must increase along the first section's normal", op)
        last = station


def _loft(o, op):
    secs = _list(o.get("sections"), "loft sections", op, 2)
    pairing, interp = o.get("pairing", "default"), o.get("interpolation", "native")
    if pairing not in ("default", "ordered") or interp not in ("native", "bounded_c1"):
        raise _bad("loft pairing must be default/ordered and interpolation native/bounded_c1", op)
    if not isinstance(o.get("ruled"), bool):
        raise _bad("loft.ruled must be true or false", op)
    if interp == "bounded_c1":
        if pairing != "ordered" or o["ruled"]:
            raise _bad("bounded_c1 needs pairing ordered and ruled false", op)
        return _bounded(secs, op)
    for s in secs:
        _plane(_obj(s, "section", op).get("plane"), op), _loop(s.get("loop"), op)


def _space_path(sp, plane, op):
    sp = _obj(sp, "path.space", op)
    ends = []
    for c in _list(sp.get("curves"), "path.space.curves", op):
        if not (isinstance(c, dict) and len(c) == 1):
            raise _bad("space curve must be one of line/bspline", op)
        (k, v), = c.items()
        if k == "line" and isinstance(v, list) and len(v) == 2:
            ends.append(tuple(_vec(p, 3, "line point", op) for p in v))
        elif k == "bspline":
            ends.append(_clamped_ends(v, _bspline(v, op, dim=3)))
        else:
            raise _bad(f"bad space curve {k!r}", op)
    _chain(ends, op, "space curves")
    if ends[0] is not None and math.dist(ends[0][0], plane[0]) > COINCIDE_TOL:
        raise _bad("the section plane must sit at the path start", op)
    aux = _obj(sp.get("aux"), "path.space.aux", op)
    params, points = _list(aux.get("params"), "aux.params", op, 2), _list(aux.get("points"), "aux.points", op, 2)
    if len(params) != len(points) or not all(_num(s) for s in params) or any(b <= a for a, b in zip(params, params[1:])):
        raise _bad("aux params must be strictly increasing, one per aux point", op)
    for p in points:
        _vec(p, 3, "aux point", op)


def _sweep(o, op):
    path = _obj(o.get("path"), "sweep path", op)
    plane = _plane(o.get("plane"), op)
    _profile(o.get("profile"), op)
    if "space" in path:
        if o["profile"].get("inner"):
            raise _bad("a space sweep section has no inner loops", op)
        return _space_path(path["space"], plane, op)
    pts = []
    for sg in _list(path.get("segments"), "sweep path segments", op):
        if not (isinstance(sg, dict) and len(sg) == 1):
            raise _bad("path segment must be one of line/arc3", op)
        (sk, sv), = sg.items()
        if sk not in ("line", "arc3") or not (isinstance(sv, list) and len(sv) == (2 if sk == "line" else 3)):
            raise _bad(f"bad path segment {sk!r}", op)
        pts.append([_vec(p, 3, "path point", op) for p in sv])
    _chain([(p[0], p[-1]) for p in pts], op, "path segments")
    if math.dist(pts[0][0], plane[0]) > COINCIDE_TOL:
        raise _bad("the profile plane must sit at the path start", op)


def _cylinder(o, op):
    _axis(o.get("axis"), op), _pos(o.get("r"), "r", op), _pos(o.get("length"), "length", op)


def _cone(o, op):
    _axis(o.get("axis"), op), _pos(o.get("length"), "length", op)
    r1, r2 = o.get("r1"), o.get("r2")
    if not all(_num(r) and r >= 0 for r in (r1, r2)) or r1 == r2 == 0:
        raise _bad("cone radii must be >= 0 and not both 0", op)


def _coil(o, op):
    _plane(o.get("plane"), op), _pos(o.get("radius"), "radius", op)
    _bspline(o.get("centre"), op, rational=False)
    sec = _obj(o.get("section"), "coil section", op)
    _plane(sec.get("plane"), op), _loop(sec.get("loop"), op)
    if o.get("slab") is not None:
        slab = _obj(o["slab"], "slab", op)
        _pos(slab.get("length"), "slab.length", op), _pos(slab.get("r"), "slab.r", op)


SHAPE_RULES = {"box": _box, "prism": _prism, "revolve": _revolve, "loft": _loft, "sweep": _sweep,
               "cylinder": _cylinder, "cone": _cone, "coil": _coil}


# Surface ops.


def _range(r, what: str, op) -> list[float]:
    lo, hi = _vec(r, 2, what, op)
    if not lo < hi:
        raise _bad(f"{what} must be increasing [from, to]", op)
    return [lo, hi]


def _patch(p, op) -> None:
    p = _obj(p, "patch", op)
    kind = p.get("kind")
    if kind not in PATCHES:
        raise _bad(f"patch.kind must be one of {PATCHES}", op)
    _plane(p.get("plane"), op), _pos(p.get("r"), "patch.r", op)
    a0, a1 = _range(p.get("angles"), "patch.angles", op)
    if a1 - a0 > 360 + 1e-9:
        raise _bad("patch.angles span at most 360 degrees", op)
    v0, v1 = _range(p.get("span"), "patch.span", op)
    if kind == "sphere" and not (-90 <= v0 and v1 <= 90):
        raise _bad("a sphere patch's span is latitudes within [-90, 90] degrees", op)
    if kind == "cone":
        ha = p.get("half_angle")
        if not (_num(ha) and 0 < abs(ha) < 90):
            raise _bad("a cone patch needs half_angle in (-90, 90), not 0", op)
        if min(p["r"] + v * math.tan(math.radians(ha)) for v in (v0, v1)) < -COINCIDE_TOL:
            raise _bad("the cone patch passes its apex within its span", op)


def _face(o, op):
    if ("patch" in o) == ("profile" in o or "plane" in o):
        raise _bad("face is {plane, profile} or {patch}", op)
    if "patch" in o:
        return _patch(o["patch"], op)
    _plane(o.get("plane"), op), _profile(o.get("profile"), op)


def _surface_extrude(o, op):
    _plane(o.get("plane"), op), _wire(o.get("wire"), op), _pos(o.get("height"), "height", op)


def _surface_revolve(o, op):
    ax = _axis(o.get("axis"), op)
    rad = _unit(o.get("radial"), "radial", op)
    if abs(sum(a * b for a, b in zip(rad, ax))) > 1e-6:
        raise _bad("radial must be perpendicular to the axis", op)
    if min(p[1] for p in _wire(o.get("wire"), op)) < -COINCIDE_TOL:
        raise _bad("surface_revolve wire needs v (radial) >= 0", op)
    if not (_num(o.get("angle")) and 0 < o["angle"] <= 360):
        raise _bad("surface_revolve angle must be in (0, 360]", op)


def _fill(o, op):
    ends = []
    for b in _list(o.get("boundary"), "fill boundary", op, 2):
        b = _obj(b, "fill boundary curve", op)
        if set(b) != {"curve", "continuity"} or b["continuity"] not in CONTINUITY:
            raise _bad(f"a fill boundary curve is {{curve, continuity of {CONTINUITY}}}", op)
        c = _obj(b["curve"], "fill curve", op)
        (k, v), = c.items() if len(c) == 1 else [(None, None)]
        if k == "line" and isinstance(v, list) and len(v) == 2:
            ends.append(tuple(_vec(p, 3, "line point", op) for p in v))
        elif k == "bspline":
            ends.append(_clamped_ends(v, _bspline(v, op, dim=3)))
        else:
            raise _bad("a fill curve is one of line/bspline", op)
    _chain(ends + ends[:1], op, "fill boundary curves")


def _sew(o, op):
    t = o.get("tolerance")
    if not (_num(t) and 0 < t <= 1):
        raise _bad("sew tolerance must be in (0, 1] mm", op)
    if not isinstance(o.get("solidify"), bool):
        raise _bad("sew.solidify must be true or false", op)


def _remove_faces(o, op):
    for s in _list(o.get("faces"), "remove_faces faces", op):
        s = _obj(s, "face selection", op)
        if set(s) == {"normal"}:
            _unit(s["normal"], "face normal", op)
        elif set(s) == {"near"}:
            _vec(s["near"], 3, "face near", op)
        else:
            raise _bad("a face selection is {normal: D} or {near: P}", op)


def _thicken(o, op):
    _pos(o.get("thickness"), "thickness", op)
    if o.get("side") not in THICKEN_SIDES or o.get("join") not in JOINS:
        raise _bad(f"thicken side must be one of {THICKEN_SIDES} and join one of {JOINS}", op)


SURFACE_RULES = {"face": _face, "surface_extrude": _surface_extrude, "surface_revolve": _surface_revolve,
                 "surface_loft": _loft, "fill": _fill, "sew": _sew, "remove_faces": _remove_faces,
                 "thicken": _thicken}


# Feature ops.


def _hole(o, op):
    for e in _list(o.get("entries"), "hole entries", op):
        e = _obj(e, "hole entry", op)
        _vec(e.get("at"), 3, "entry.at", op), _unit(e.get("dir"), "entry.dir", op), _pos(e.get("length"), "entry.length", op)
    r = _pos(o.get("r"), "hole r", op)
    for key, size in (("counterbore", "depth"), ("countersink", "h")):
        if o.get(key) is not None:
            v = _obj(o[key], key, op)
            if _pos(v.get("r"), f"{key}.r", op) <= r:
                raise _bad(f"{key}.r must exceed the hole r", op)
            _pos(v.get(size), f"{key}.{size}", op)
    _nonneg(o.get("backoff"), "backoff", op)
    if not isinstance(o.get("flush"), bool):
        raise _bad("hole.flush must be true or false", op)


def _rigid(m, op) -> None:
    if not (isinstance(m, list) and len(m) == 3):
        raise _bad("a copy is a 3x4 matrix", op)
    rot = [_vec(r, 4, "copy row", op)[:3] for r in m]
    if any(abs(sum(a * b for a, b in zip(rot[i], rot[j])) - (i == j)) > 1e-6 for i in range(3) for j in range(3)):
        raise _bad("a copy must be rigid (orthonormal rotation)", op)
    a, b, c = rot
    if a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0]) < 0:
        raise _bad("a copy must not mirror", op)


def _pattern(o, op, seen: dict[str, str]):
    if o.get("mode") not in ("add", "cut"):
        raise _bad("pattern mode must be add or cut", op)
    base = o.get("base")
    if isinstance(base, dict):
        if o["mode"] != "cut" or set(base) - {"hole", "backoffs_of"}:
            raise _bad("a hole base is {hole, backoffs_of} and cuts", op)
        _hole(_obj(base.get("hole"), "base hole", op), op)
        ref = base.get("backoffs_of")
        if ref is not None and seen.get(ref) != "hole":
            raise _bad("backoffs_of must name an earlier hole op", op)
    else:
        for s in _list(base, "pattern base", op):
            kind = _obj(s, "base shape", op).get("op")
            if kind not in SHAPE_RULES:
                raise _bad(f"a pattern base piece is a shape op, not {kind!r}", op)
            SHAPE_RULES[kind](s, op)
    for m in _list(o.get("copies"), "pattern copies", op):
        _rigid(m, op)


def _text(o, op):
    _plane(o.get("plane"), op)
    if not (isinstance(o.get("string"), str) and o["string"].strip()):
        raise _bad("text string must be non-empty", op)
    font = _obj(o.get("font"), "font", op)
    _file(font.get("path"), "font.path", op)
    if not (isinstance(font.get("sha256"), str) and _HEX64.fullmatch(font["sha256"])):
        raise _bad("font.sha256 must be 64 lowercase hex digits", op)
    if not (isinstance(font.get("index"), int) and font["index"] >= 0):
        raise _bad("font.index must be an integer >= 0", op)
    _pos(o.get("size"), "size", op), _nonneg(o.get("backoff"), "backoff", op)
    if not (_num(o.get("depth")) and o["depth"] != 0):
        raise _bad("text depth must be non-zero (> 0 raised, < 0 engraved)", op)


def _shell(o, op):
    _pos(o.get("thickness"), "thickness", op)
    for d in o.get("open") or []:
        _unit(d, "open direction", op)
    for w in o.get("walls") or []:
        w = _obj(w, "wall", op)
        _unit(w.get("normal"), "wall normal", op), _pos(w.get("thickness"), "wall thickness", op)


def _require(o, op):
    keys = set(o) & {"cylinder", "edges", "inside", "outside"}
    if len(keys) != 1:
        raise _bad("require needs exactly one predicate", op)
    k = keys.pop()
    if k == "cylinder":
        _axis(_obj(o[k], "cylinder", op).get("axis"), op), _pos(o[k].get("r"), "r", op)
    elif k == "edges":
        if isinstance(o[k], dict) and "group" in o[k]:
            raise _bad("require edges take a SELECT", op)
        _select(o[k], op, True)
    else:
        for p in _list(o[k], f"{k} probes", op):
            _vec(p, 3, "probe", op)


def _expect(e, op) -> None:
    e = _obj(e, "expect", op)
    if len(e) != 1 or next(iter(e)) not in ("removes", "adds") or next(iter(e.values())) not in CODES["target_not_found"]:
        raise _bad("expect is {removes: CODE} or {adds: CODE} with a target_not_found code", op)


def _id(o, seen: dict[str, str]) -> str:
    """A new op's id (unique, non-empty) after checking its kind is a protocol op."""
    oid = o.get("id") if isinstance(o, dict) else None
    if not (isinstance(oid, str) and oid) or oid in seen:
        raise _bad("every op needs a unique non-empty id", oid)
    if o.get("op") not in ALL_OPS:
        raise PlanError("unsupported", f"unknown op {o.get('op')!r}", oid)
    return oid


def _fields(o: dict, oid: str, seen: dict[str, str]) -> None:
    """An op's own fields by its kind's rule (no body bookkeeping)."""
    kind = o["op"]
    if kind in SHAPE_OPS:
        if o.get("mode", "add") not in MODES:
            raise _bad(f"mode must be one of {MODES}", oid)
        if o.get("expect") is not None:
            _expect(o["expect"], oid)
        SHAPE_RULES[kind](o, oid)
    elif kind in SURFACE_OPS:
        if kind in SURFACE_SHAPES and o.get("mode", "add") not in SURFACE_MODES or o.get("expect") is not None:
            raise _bad(f"a surface shape's mode is one of {SURFACE_MODES} (no expect)", oid)
        SURFACE_RULES[kind](o, oid)
    elif kind in ("fillet", "chamfer"):
        _select(o.get("edges"), oid), _pos(o.get("r" if kind == "fillet" else "d"), "size", oid)
    elif kind == "boolean":
        tool = o.get("tool_body")
        if o.get("mode") not in ("add", "cut", "common") or not isinstance(tool, str) or tool == o.get("body", "part"):
            raise _bad("boolean needs mode add/cut/common and another body", oid)
    elif kind == "require":
        _require(o, oid)
    elif kind == "pattern":
        _pattern(o, oid, seen)
    else:
        {"hole": _hole, "text": _text, "shell": _shell}[kind](o, oid)


def _op(o, seen: dict[str, str], bodies: set[str], edit: bool) -> None:
    """One plan op: its id, the bodies it needs / makes / consumes, then its fields."""
    oid = _id(o, seen)
    kind, body = o["op"], o.get("body", "part")
    seen[oid] = kind
    if kind in SHAPE_OPS or kind in SURFACE_SHAPES:
        bmode = o.get("mode", "add")
        if edit and body == "part" and bmode == "new":
            raise _bad("an edit cannot replace the input body", oid)
        if bmode == "new" and body in bodies:
            raise _bad(f"body {body!r} already exists", oid)
        if bmode in ("cut", "common") and body not in bodies:
            raise _bad(f"{bmode} needs an existing body {body!r}", oid)
        if o.get("expect") is not None and (body not in bodies or bmode == "new"):
            raise _bad("expect needs a boolean on an existing body", oid)
        bodies.add(body)
    elif body not in bodies:
        raise _bad(f"{kind} needs an existing body {body!r}", oid)
    elif kind == "boolean":
        if o.get("tool_body") not in bodies:
            raise _bad("boolean needs mode add/cut/common and another body", oid)
        if not o.get("keep_tool", False):
            bodies.discard(o["tool_body"])
    _fields(o, oid, seen)


def _plan(ops, edit: bool, heal: bool = False) -> set[str]:
    """A create / edit plan (``edit``: body "part" exists), or a heal job's ops (edit rules plus HEAL_OPS); the ids of
    its ops (a feature_repair target's too)."""
    if not (isinstance(ops, list) and ops):
        raise _bad("ops must be a non-empty list", None)
    seen: dict[str, str] = {}
    bodies = {"part"} if edit else set()
    for o in ops:
        if heal and isinstance(o, dict) and o.get("op") in HEAL_OPS:
            oid = o.get("id")
            if not (isinstance(oid, str) and oid) or oid in seen:
                raise _bad("every op needs a unique non-empty id", oid)
            seen[oid] = o["op"]
            o = _repair(o, oid)
            if o is None:
                continue
        _op(o, seen, bodies, edit)
    if heal and not set(seen.values()) & set(HEAL_OPS):
        raise _bad(f"a heal job has at least one of {HEAL_OPS}", None)
    if bodies != {"part"}:
        raise _bad(f"plan must end with exactly the body 'part', has {sorted(bodies)}", None)
    return set(seen)


def _boolean(o: dict) -> bool:
    """An op that fuses / cuts / intersects with an existing body (a boolean focus or H2 target)."""
    kind = o.get("op")
    return kind in ("boolean", "hole", "pattern", "text") or (kind in SHAPE_OPS and o.get("mode", "add") != "new")


def _repair(o: dict, oid: str) -> dict | None:
    """A heal op: None for shape_repair; a feature_repair's target, which is then checked as a plan op."""
    if o["op"] == "shape_repair":
        if not {"id", "op"} <= set(o) <= {"id", "op", "body_kind"} or o.get("body_kind", "solid") not in BODY_KINDS:
            raise _bad(f"shape_repair has no fields besides id, op and an optional body_kind of {BODY_KINDS}", oid)
        return None
    if set(o) - {"id", "op", "target", "strategy", "findings"}:
        raise _bad("feature_repair has id, op, target, strategy and findings only", oid)
    target = _obj(o.get("target"), "feature_repair.target", oid)
    kind = "edge" if target.get("op") in ("fillet", "chamfer") else "boolean" if _boolean(target) else None
    if kind is None or target.get("body", "part") != "part":
        raise _bad("a feature_repair target is a fillet / chamfer or a boolean op on body 'part'", oid)
    if o.get("strategy") is not None and H2_STRATEGIES.get(o["strategy"]) != kind:
        strategies = [s for s, k in H2_STRATEGIES.items() if k == kind]
        raise _bad(f"strategy must be null or one of {strategies} for this target", oid)
    if o.get("findings") is not None:
        _findings(o["findings"], oid)
    return target


def _ref(r, what: str) -> dict:
    """A REF: a plain file of the job folder, its SHA-256 and format."""
    r = _obj(r, what, None)
    _file(r.get("path"), f"{what}.path", None)
    sha = r.get("sha256")
    if not (isinstance(sha, str) and _HEX64.fullmatch(sha)) or r.get("format") not in ("brep", "step"):
        raise _bad(f"{what} needs a 64-hex sha256 and format brep or step", None)
    return r


def _labels(labels) -> None:
    """The input's face LABELs in MapShapes order (null: none known); the worker checks their count."""
    if labels is None:
        return
    for lab in _list(labels, "labels", None, 0):
        lab = _obj(lab, "label", None)
        names = [lab.get("origin"), lab.get("sub")]
        src = lab.get("source")
        if set(lab) - {"origin", "sub", "source"} or not all(v is None or isinstance(v, str) for v in names) or not (
                src is None or (isinstance(src, int) and not isinstance(src, bool) and src >= 0)):
            raise _bad("a label is {origin: str | null, sub: str | null, source: int >= 0 | null}", None)


def _entities(e, what: str, op: str | None) -> None:
    for kind, idx in _obj(e, what, op).items():
        if kind not in ENTITY_KINDS or not (isinstance(idx, list) and all(
                isinstance(i, int) and not isinstance(i, bool) and i >= 1 for i in idx)):
            raise _bad(f"{what} maps {ENTITY_KINDS} to 1-based MapShapes indices", op)


def _findings(fs, op: str | None) -> None:
    ids: set[str] = set()
    for f in _list(fs, "findings", op, 0):
        f = _obj(f, "finding", op)
        if set(f) != set(FINDING_FIELDS):
            raise _bad(f"a finding has exactly the fields {FINDING_FIELDS}", op)
        if not (isinstance(f["id"], str) and f["id"]) or f["id"] in ids:
            raise _bad("finding ids must be unique non-empty strings", op)
        ids.add(f["id"])
        if f["source"] not in SOURCES or f["kind"] not in SEVERITY_ORDER or type(f["severity"]) is not int \
                or f["severity"] != SEVERITY_ORDER.index(f["kind"]):
            raise _bad("a finding needs a source of SOURCES, a kind of SEVERITY_ORDER and severity = its index", op)
        if not (f["op"] is None or isinstance(f["op"], str)) or not isinstance(f["detail"], str) or any(
                v is not None and not isinstance(v, dict) for v in (f["measured"], f["expected"])):
            raise _bad("finding op is an id or null, measured / expected objects or null, detail a string", op)
        _entities(f["entities"], "finding entities", op)


def _diagnosis(req: dict) -> None:
    ops = _list(req.get("ops"), "ops", None, 0)
    seen: dict[str, str] = {}
    for o in ops:
        oid = _id(o, seen)
        seen[oid] = o["op"]
        _fields(o, oid, seen)
    focus = _obj(req.get("focus"), "focus", None)
    kind, target, tool = focus.get("kind"), focus.get("op"), focus.get("tool")
    if kind not in FOCUS_KINDS or set(focus) - {"op", "kind", "tool"}:
        raise _bad(f"focus is {{op, kind, tool}} with kind one of {FOCUS_KINDS}", None)
    if target is not None and target not in seen:
        raise _bad("focus.op must name an op of ops", None)
    o = next((o for o in ops if o["id"] == target), None)
    if kind == "fillet" and (o is None or o["op"] not in ("fillet", "chamfer")):
        raise _bad("a fillet focus names a fillet / chamfer op", None)
    if kind == "boolean" and (o is None or not _boolean(o)):
        raise _bad("a boolean focus names a boolean op", None)
    if tool is not None:
        if kind != "boolean":
            raise _bad("focus.tool is the other argument of a boolean focus", None)
        _ref(tool, "focus.tool")


def request_mode(req: dict) -> str:
    """The request's mode: ``mode``, or derived from ``input`` (null: create, else edit)."""
    return req.get("mode") or ("create" if req.get("input") is None else "edit")


def requested_kind(ops: Iterable[dict], kind: str = "solid") -> str:
    """The BODY_KINDS a result must be: ``kind`` (the input's ``body_kind``; a create starts solid) as ``ops`` on body
    "part" leave it, in order: a surface shape or remove_faces makes a surface, sew a surface (a solid with
    ``solidify``), thicken a solid, shape_repair its ``body_kind`` (default solid); every other op keeps it. The worker
    judges and labels its result by it; the API's design kind (``surface_body_check.spec_body_kind``) is this rule on a
    ModelSpec's active ops."""
    for o in ops:
        t = o.get("op")
        if o.get("body", "part") != "part":
            continue
        if t in SURFACE_SHAPES or t == "remove_faces":
            kind = "surface"
        elif t == "sew":
            kind = "solid" if o.get("solidify") else "surface"
        elif t == "thicken":
            kind = "solid"
        elif t == "shape_repair":
            kind = o.get("body_kind", "solid")
    return kind


def validate_request(req: dict) -> None:
    """Raise PlanError unless ``req`` is a well-formed request; workers call this before touching geometry."""
    if not isinstance(req, dict) or req.get("protocol") != PROTOCOL:
        raise _bad(f"protocol must be {PROTOCOL}", None)
    if req.get("tool") not in TOOLS:
        raise _bad(f"tool must be one of {TOOLS}", None)
    inp, mode = req.get("input"), request_mode(req)
    if mode not in REQUEST_MODES or (inp is None) != (mode == "create"):
        raise _bad(f"mode must be one of {REQUEST_MODES}; create takes no input, every other mode the exact part", None)
    if MODE_TOOLS.get(mode, req["tool"]) != req["tool"]:
        raise PlanError("unsupported", f"{mode} runs on {MODE_TOOLS[mode]} only", code="unsupported_tool_mode")
    if inp is not None:
        _ref(inp, "input")
        if inp.get("prepare") not in (None, "base") or (inp.get("prepare") and mode != "edit"):
            raise _bad("input.prepare is null or 'base' (an edit of an imported STEP base)", None)
        if inp.get("body_kind", "solid") not in BODY_KINDS or (inp.get("prepare") and inp.get("body_kind") == "surface"):
            raise _bad(f"input.body_kind is one of {BODY_KINDS} (an imported base is a solid)", None)
    outputs = req.get("outputs")
    if mode in ("diagnose", "inspect"):
        if outputs:
            raise _bad(f"{mode} writes no part: outputs must be empty", None)
    elif not (isinstance(outputs, list) and outputs and set(outputs) <= {"brep", "step"}):
        raise _bad("outputs must be a non-empty subset of brep/step", None)
    if mode in ("heal", "diagnose"):
        _labels(req.get("labels"))
    if mode == "diagnose":
        return _diagnosis(req)
    if mode == "inspect":
        _entities(req.get("entities"), "entities", None)
        views = _list(req.get("renders"), "renders", None, 0)
        if not all(v in VIEWS for v in views) or len(set(views)) != len(views) or len(views) > MAX_RENDERS:
            raise _bad(f"renders are at most {MAX_RENDERS} different views of {sorted(VIEWS)}", None)
        return
    ids = _plan(req.get("ops"), edit=inp is not None, heal=mode == "heal")
    steps = req.get("steps")
    if steps is not None and not (isinstance(steps, list) and len(set(steps)) == len(steps)
                                  and all(isinstance(i, str) and i in ids for i in steps)):
        raise _bad("steps must name distinct ops of ops", None)


# Mode results (heal / diagnose / inspect).


def _stats(s, what: str) -> None:
    s = _obj(s, what, None)
    counts = [s.get(k) for k in ("solids", "faces", "free_edges")]
    if set(s) != set(STATS_FIELDS) or not isinstance(s["valid"], bool) or not all(
            isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in counts) or not _num(s["volume"]):
        raise _bad(f"{what} has exactly {STATS_FIELDS}", None)
    _vec(s["bbox"], 6, f"{what}.bbox", None), _nonneg(s["max_tolerance"], f"{what}.max_tolerance", None)


def _heal(h) -> None:
    h = _obj(h, "heal", None)
    if set(h) != {"stages", "attempts", "precheck", "accepted", "rejected_reason"}:
        raise _bad("heal has exactly stages, attempts, precheck, accepted, rejected_reason", None)
    for s in _list(h["stages"], "heal.stages", None, 0):
        s = _obj(s, "stage", None)
        if set(s) != {"op", "name", "changed", "before", "after"} or s["name"] not in H1_STAGES or not isinstance(
                s["changed"], bool) or not isinstance(s["op"], str):
            raise _bad(f"a stage is {{op, name of {H1_STAGES}, changed, before, after}}", None)
        _stats(s["before"], "stage.before"), _stats(s["after"], "stage.after")
    for a in _list(h["attempts"], "heal.attempts", None, 0):
        a = _obj(a, "attempt", None)
        used = a.get("findings_used")
        if set(a) != {"op", "strategy", "ok", "reason", "findings_used"} or a["strategy"] not in H2_STRATEGIES \
                or not isinstance(a["ok"], bool) or not isinstance(a["op"], str) \
                or not (a["reason"] is None or isinstance(a["reason"], str)) \
                or not (isinstance(used, list) and all(isinstance(i, str) for i in used)):
            raise _bad("an attempt is {op, strategy of H2_STRATEGIES, ok, reason, findings_used: [id]}", None)
    p = h["precheck"]
    if p is not None and (not isinstance(p, dict) or set(p) != {"op", "kind", "measured", "limit"}
                          or p["kind"] not in PRECHECKS or not (_num(p["measured"]) and _num(p["limit"]))):
        raise _bad(f"precheck is null or {{op, kind of {PRECHECKS}, measured, limit}}", None)
    why = h["rejected_reason"]
    if not isinstance(h["accepted"], bool) or h["accepted"] != (why is None) or (why is not None and not (
            isinstance(why, list) and why and set(why) <= set(HEAL_REASONS))):
        raise _bad("rejected_reason is null when accepted, else a non-empty list of HEAL_REASONS", None)


def _inspect(i) -> None:
    i = _obj(i, "inspect", None)
    if set(i) != {"summary", "descriptors", "sections", "renders"}:
        raise _bad("inspect has exactly summary, descriptors, sections, renders", None)
    _obj(i["summary"], "inspect.summary", None)
    for d in _list(i["descriptors"], "inspect.descriptors", None, 0):
        d = _obj(d, "descriptor", None)
        if set(d) != {"type", "index", "descriptor"} or d["type"] not in ENTITY_KINDS or not (
                isinstance(d["index"], int) and d["index"] >= 1) or not (d["descriptor"] is None or isinstance(
                d["descriptor"], dict)):
            raise _bad("a descriptor is {type, index (1-based), descriptor: {} | null}", None)
    for s in _list(i["sections"], "inspect.sections", None, 0):
        _obj(s, "section", None)
    views = []
    for r in _list(i["renders"], "inspect.renders", None, 0):
        r = _obj(r, "render", None)
        if not {"view", "highlights", "path"} <= set(r) <= {"view", "highlights", "path", "sha256", "bytes"} or r[
                "view"] not in VIEWS:
            raise _bad("a render is {view of VIEWS, highlights, path} (+ sha256, bytes)", None)
        _entities(r["highlights"], "render highlights", None), _file(r["path"], "render path", None)
        views.append(r["view"])
    if len(set(views)) != len(views) or len({r["path"] for r in i["renders"]}) != len(views) \
            or len(views) > MAX_RENDERS:
        raise _bad(f"at most {MAX_RENDERS} renders, one per view and path", None)


def _steps(steps) -> None:
    for s in _list(steps, "steps", None, 0):
        s = _obj(s, "step", None)
        if set(s) != {"op", "before", "after", "tools"} or not isinstance(s["op"], str) or s["after"] is None:
            raise _bad("a step is {op, before, after, tools} with an after file", None)
        for f in (s["before"], s["after"], s["tools"]):
            if f is not None and not (isinstance(f, dict) and set(f) == {"path", "sha256", "bytes"}
                                      and isinstance(f["sha256"], str) and isinstance(f["bytes"], int)):
                raise _bad("a step file is {path, sha256, bytes}", None)
            if f is not None:
                _file(f["path"], "step file", None)


#: result key of each mode's section
SECTIONS = {"heal": "heal", "diagnose": "findings", "inspect": "inspect"}


def validate_result(result: dict) -> None:
    """Raise PlanError("internal") unless the mode sections of a result are well formed: only the result's own
    ``mode`` has one (heal / findings / inspect), present when ``ok``, and an ok heal is accepted; ``steps`` (when
    present) are STEP entries. run.py checks every result it writes; the API may check again."""
    mode, ok = result.get("mode"), result.get("ok")
    try:
        if result.get("body_kind") not in (None, *BODY_KINDS):
            raise _bad(f"body_kind is null or one of {BODY_KINDS}", None)
        if result.get("steps") is not None:
            _steps(result["steps"])
        for m, key in SECTIONS.items():
            if result.get(key) is None:
                if ok and m == mode:
                    raise _bad(f"an ok {mode} result needs {key}", None)
                continue
            if m != mode:
                raise _bad(f"{key} belongs to mode {m}", None)
            {"heal": _heal, "findings": lambda f: _findings(f, None), "inspect": _inspect}[key](result[key])
        if ok and mode == "heal" and not result["heal"]["accepted"]:
            raise _bad("an ok heal result is accepted", None)
    except PlanError as e:
        raise PlanError("internal", f"malformed {mode} result: {e}") from None
