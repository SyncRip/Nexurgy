"""Native OCP helper layer of the API process (native-OCP kernel design §9.1): plain functions over plain OCP shapes.

There are no wrapper classes. Shapes are ``TopoDS_*`` objects in and out, points and directions are numpy float arrays
of shape (3,), transforms are ``gp_Trsf``. Each module covers one concern:

- :mod:`.vec`: point / direction math and the plane frames and placements (``gp_Ax3``, ``gp_Trsf``) the API code uses.
- :mod:`.topo`: the boundary helper :func:`.topo.shape_of`, sub-shape listing (explorer order, each once), geometry type,
  per-entity reads (edge end points, face normals, wires), compounds, moves and the plane split.
- :mod:`.props`: volume, area, length, centre, bounding box, distance and the build metrics.
- :mod:`.io`: STEP / BREP read and write, the single-part import and the export artifacts.
- :mod:`.gltf`: the GLB writer.
- :mod:`.hlr`: exact hidden-line projection (the polygonal one is :mod:`app.cad.hlr_poly`).
- :mod:`.text`: glyph faces of a text line.
- :mod:`.features`: edge selection, hole detection and the hole callout text.

The package ``__init__`` imports nothing, so a module of :mod:`app.cad` can import one helper module without pulling in
the others (and without import cycles through :mod:`app.cad.assembly_step`). Every function here returns plain OCP
shapes or data.
"""
