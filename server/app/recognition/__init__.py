"""Drawing recognition (task 10-29, profile ``dr-2d``): PDF / image engineering drawings → editable 2D drafting
content with manufacturing semantics, sources and review status. See ``.trellis/tasks/10-29-drawing-recognition``.

Pure library modules (no ORM / DB): ``ir`` (page IR contract), ``profile`` (limits), ``source`` (intake),
``pdf_vector`` / ``raster`` / ``ocr`` (front-ends), ``assemble`` / ``views`` (semantics and binding), ``replica``
(DraftState). The service layer is ``app/services/drawing_recognition.py``.
"""
