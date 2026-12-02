import { describe, expect, it } from 'vitest';
import { glbMeshDoc } from './glbMesh';

/** A one-triangle GLB (metres, +Y up) under a node moved 10 mm along +Y. */
function triangleGlb(): ArrayBuffer {
  const bin = new ArrayBuffer(44);
  new Float32Array(bin, 0, 9).set([0, 0, 0, 0.001, 0, 0, 0, 0.002, 0]);
  new Uint16Array(bin, 36, 3).set([0, 1, 2]);
  const json = new TextEncoder().encode(JSON.stringify({
    asset: { version: '2.0' }, scene: 0, scenes: [{ nodes: [0] }], nodes: [{ mesh: 0, translation: [0, 0.01, 0] }],
    meshes: [{ primitives: [{ attributes: { POSITION: 0 }, indices: 1 }] }],
    accessors: [{ bufferView: 0, componentType: 5126, count: 3, type: 'VEC3', min: [0, 0, 0], max: [0.001, 0.002, 0] },
      { bufferView: 1, componentType: 5123, count: 3, type: 'SCALAR' }],
    bufferViews: [{ buffer: 0, byteOffset: 0, byteLength: 36 }, { buffer: 0, byteOffset: 36, byteLength: 6 }],
    buffers: [{ byteLength: 44 }],
  }));
  const jsonLength = Math.ceil(json.length / 4) * 4;
  const out = new ArrayBuffer(12 + 8 + jsonLength + 8 + bin.byteLength);
  const dv = new DataView(out);
  dv.setUint32(0, 0x46546c67, true);
  dv.setUint32(4, 2, true);
  dv.setUint32(8, out.byteLength, true);
  dv.setUint32(12, jsonLength, true);
  dv.setUint32(16, 0x4e4f534a, true);
  new Uint8Array(out, 20, jsonLength).fill(0x20).set(json);
  dv.setUint32(20 + jsonLength, bin.byteLength, true);
  dv.setUint32(24 + jsonLength, 0x004e4942, true);
  new Uint8Array(out, 28 + jsonLength).set(new Uint8Array(bin));
  return out;
}

describe('GLB fallback geometry (AC39-P6)', () => {
  it('reads a GLB as the part viewer does: metres to mm, +Y up to +Z up, node transforms applied', async () => {
    const doc = await glbMeshDoc(triangleGlb());
    expect(doc.faces).toHaveLength(1);
    expect(doc.faces[0].positions.map((n) => Math.round(n * 1e6) / 1e6 + 0)).toEqual([0, 0, 10, 1, 0, 10, 0, 0, 12]);
    expect(doc.faces[0].indices).toEqual([0, 1, 2]);
  });
});
