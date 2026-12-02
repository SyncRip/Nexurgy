// Decode a model stage preview GLB (server app/cad/preview_glb.py, `partroute-preview/1`) into the viewer's
// `partroute-mesh/1` document: positions are already mm / +Z up (the root node's glTF transform is ignored), face k and
// edge k carry the 1-based MapShapes number k, so face / edge index k - 1 is what diagnosis findings name. The GLB also
// says which op each face descends from (`faceOrigins`, by face index; null when unknown).

import type { MeshDoc, MeshEdge, MeshFace } from '../../../three/viewer';

interface Accessor { bufferView: number; byteOffset?: number; componentType: number; count: number; type: string; min?: number[]; max?: number[] }
interface View { byteOffset?: number; byteLength: number }
interface Primitive { attributes: Record<string, number>; indices: number; mode: number }
interface Gltf {
  asset: { extras?: { format?: string; faces?: number; edges?: number; face_origins?: (string | null)[] | null } };
  meshes: { primitives: Primitive[] }[];
  accessors: Accessor[];
  bufferViews: View[];
}

const MAGIC = 0x46546c67;

export type PreviewDoc = MeshDoc & { faceOrigins: (string | null)[] | null };

export function decodePreviewGlb(buffer: ArrayBuffer): PreviewDoc {
  const dv = new DataView(buffer);
  if (buffer.byteLength < 20 || dv.getUint32(0, true) !== MAGIC) throw new Error('not a GLB');
  const jsonLength = dv.getUint32(12, true);
  const gltf = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 20, jsonLength))) as Gltf;
  const binStart = 20 + jsonLength + 8;
  const read = (i: number): Float32Array | Uint32Array => {
    const a = gltf.accessors[i];
    const view = gltf.bufferViews[a.bufferView];
    const n = a.count * (a.type === 'VEC3' ? 3 : 1);
    const offset = binStart + (view.byteOffset ?? 0) + (a.byteOffset ?? 0);
    return a.componentType === 5125 ? new Uint32Array(buffer, offset, n) : new Float32Array(buffer, offset, n);
  };
  const extras = gltf.asset.extras ?? {};
  const prims = gltf.meshes[0]?.primitives ?? [];
  const tri = prims.find((p) => p.mode === 4 && '_FACE_ID' in p.attributes);
  const line = prims.find((p) => p.mode === 1 && '_EDGE_ID' in p.attributes);

  const faces: MeshFace[] = Array.from({ length: extras.faces ?? 0 }, (_, i) => emptyFace(i + 1));
  let box: { min: number[]; max: number[] } | null = null;
  if (tri) {
    const pos = read(tri.attributes.POSITION);
    const ids = read(tri.attributes._FACE_ID);
    const idx = read(tri.indices);
    const acc = gltf.accessors[tri.attributes.POSITION];
    if (acc.min && acc.max) box = { min: acc.min, max: acc.max };
    // Every face owns a contiguous run of vertices, then of triangles (both in face order).
    const start = new Map<number, number>();
    for (let v = 0; v < ids.length; v++) {
      const k = ids[v];
      if (!start.has(k)) start.set(k, v);
      while (faces.length < k) faces.push(emptyFace(faces.length + 1));
      faces[k - 1].positions.push(pos[v * 3], pos[v * 3 + 1], pos[v * 3 + 2]);
    }
    for (let t = 0; t < idx.length; t++) {
      const k = ids[idx[t]];
      faces[k - 1].indices.push(idx[t] - start.get(k)!);
    }
    for (const f of faces) f.center = centroid(f.positions);
  }
  const edges: MeshEdge[] = Array.from({ length: extras.edges ?? 0 }, (_, i) => ({ id: i + 1, kind: 'edge', points: [] }));
  if (line) {
    const pos = read(line.attributes.POSITION);
    const ids = read(line.attributes._EDGE_ID);
    for (let v = 0; v < ids.length; v++) {
      const k = ids[v];
      while (edges.length < k) edges.push({ id: edges.length + 1, kind: 'edge', points: [] });
      edges[k - 1].points.push([pos[v * 3], pos[v * 3 + 1], pos[v * 3 + 2]]);
    }
  }
  const bbox = box ? { min: box.min, max: box.max, size: box.max.map((x, i) => x - box!.min[i]) } : {};
  return { format: extras.format ?? 'partroute-preview/1', bbox, faces, edges, faceOrigins: extras.face_origins ?? null };
}

function emptyFace(id: number): MeshFace {
  return { id, surface: 'face', center: [0, 0, 0], area: 0, positions: [], indices: [] };
}

function centroid(p: number[]): number[] {
  const n = p.length / 3;
  if (!n) return [0, 0, 0];
  const c = [0, 0, 0];
  for (let i = 0; i < p.length; i += 3) { c[0] += p[i]; c[1] += p[i + 1]; c[2] += p[i + 2]; }
  return c.map((x) => x / n);
}
