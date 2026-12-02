// AC39-P6: a part definition without a readable mesh_json is drawn in the saved assembly preview from its GLB. The GLB is
// read as the part viewer reads one (Viewer.setGlb: metres, +Y up) and flattened into one face of a mesh document in the
// viewer's mm, +Z up — display only (no face ids, so no per-face colors).
import * as THREE from 'three';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import type { MeshDoc } from '../../three/viewer';

const TO_VIEWER = new THREE.Matrix4().makeRotationX(Math.PI / 2).multiply(new THREE.Matrix4().makeScale(1000, 1000, 1000));

export async function glbMeshDoc(buffer: ArrayBuffer): Promise<MeshDoc> {
  const gltf = await new GLTFLoader().parseAsync(buffer, '');
  gltf.scene.updateMatrixWorld(true);
  const positions: number[] = [];
  const indices: number[] = [];
  const v = new THREE.Vector3();
  gltf.scene.traverse((o) => {
    const mesh = o as THREE.Mesh;
    const pos = mesh.isMesh ? mesh.geometry.getAttribute('position') : undefined;
    if (!pos) return;
    const toViewer = TO_VIEWER.clone().multiply(mesh.matrixWorld);
    const base = positions.length / 3;
    for (let i = 0; i < pos.count; i++) {
      v.fromBufferAttribute(pos, i).applyMatrix4(toViewer);
      positions.push(v.x, v.y, v.z);
    }
    const index = mesh.geometry.getIndex();
    for (let i = 0; i < (index ? index.count : pos.count); i++) indices.push(base + (index ? index.getX(i) : i));
  });
  return { format: 'glb', bbox: {}, edges: [], faces: [{ id: 1, surface: 'mesh', center: [0, 0, 0], area: 0, positions, indices }] };
}
