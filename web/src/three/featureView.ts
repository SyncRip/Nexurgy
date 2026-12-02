// Small feature viewer for the homepage "model" deliverable: the full bracket (ribs, pocket,
// counterbores, bearing bores, tapped holes) with one feature category highlighted at a time.
// It renders only while on screen and the tab is visible; reduced motion keeps it still.
import * as THREE from 'three';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';
import type { BracketParams, FeatureRef } from '../domain/types';
import { buildBracket, makeMaterials, setHighlight, type BracketBuild } from './geometry';

export { webglAvailable } from './hero';

/** Front-right-above view: shows the wall face (bores, tapped holes) and the base top (counterbores, pocket). */
const VIEW_DIR = new THREE.Vector3(0.95, 0.78, 1.3).normalize();
const FOV = 26;

export class FeatureScene {
  private renderer: THREE.WebGLRenderer;
  private scene = new THREE.Scene();
  private camera = new THREE.PerspectiveCamera(FOV, 1, 5, 3000);
  private mats = makeMaterials();
  private bracket: BracketBuild;
  private pivot = new THREE.Group();
  private radius = 100;
  private clock = new THREE.Clock();
  private t = 0;
  private raf = 0;
  private running = false;
  private visible = false;
  private disposed = false;
  private io: IntersectionObserver;
  private ro: ResizeObserver;
  private onVis = () => this.syncRunning();

  constructor(
    private host: HTMLElement,
    params: BracketParams,
    private opts: { reducedMotion: boolean; accent: string; edge: string },
  ) {
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.05;
    this.renderer.domElement.setAttribute('aria-hidden', 'true');
    host.appendChild(this.renderer.domElement);

    const pmrem = new THREE.PMREMGenerator(this.renderer);
    this.scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    pmrem.dispose();
    const key = new THREE.DirectionalLight(0xffffff, 2);
    key.position.set(160, 260, 220);
    this.scene.add(key, new THREE.HemisphereLight(0xe6edf5, 0x1a1f26, 0.45));

    this.mats.highlight.emissiveIntensity = 0.6;
    this.mats.highlight.opacity = 0.92;

    this.bracket = buildBracket(params, this.mats, { edges: true });
    this.bracket.edges.forEach((e) => ((e.material as THREE.LineBasicMaterial).opacity = 0.5));
    this.tint(opts);
    const box = new THREE.Box3().setFromObject(this.bracket.group);
    this.bracket.group.position.sub(box.getCenter(new THREE.Vector3()));
    this.radius = box.getBoundingSphere(new THREE.Sphere()).radius;
    this.pivot.add(this.bracket.group);
    this.scene.add(this.pivot);

    this.io = new IntersectionObserver((es) => {
      this.visible = es.some((e) => e.isIntersecting);
      this.syncRunning();
    });
    this.io.observe(host);
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(host);
    document.addEventListener('visibilitychange', this.onVis);
    this.resize();
  }

  /** Re-tints the highlight and the edges, e.g. after the page theme changed. Mutates the existing materials only. */
  setColors(colors: { accent: string; edge: string }) {
    this.tint(colors);
    this.render();
  }

  // Highlights use the page accent so the model and the feature list read as one.
  private tint({ accent, edge }: { accent: string; edge: string }) {
    const a = new THREE.Color(accent);
    this.mats.highlight.color.copy(a);
    this.mats.highlight.emissive.copy(a).multiplyScalar(0.7);
    this.bracket.edges.forEach((e) => (e.material as THREE.LineBasicMaterial).color.set(edge));
  }

  /** Shows one feature category (or none) on the model. */
  setHighlight(ref: FeatureRef | null) {
    setHighlight(this.bracket, ref ? [ref] : []);
    this.render();
  }

  setReducedMotion(reduced: boolean) {
    this.opts.reducedMotion = reduced;
    this.syncRunning();
    this.render();
  }

  private resize() {
    const w = this.host.clientWidth || 1;
    const h = this.host.clientHeight || 1;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    const vfov = THREE.MathUtils.degToRad(FOV);
    const hfov = 2 * Math.atan(Math.tan(vfov / 2) * this.camera.aspect);
    const dist = (this.radius / Math.sin(Math.min(vfov, hfov) / 2)) * 0.98;
    this.camera.position.copy(VIEW_DIR).multiplyScalar(dist);
    this.camera.lookAt(0, 0, 0);
    this.camera.updateProjectionMatrix();
    this.render();
  }

  private syncRunning() {
    const should = this.visible && !document.hidden && !this.disposed && !this.opts.reducedMotion;
    if (should && !this.running) {
      this.running = true;
      this.clock.getDelta();
      this.loop();
    } else if (!should && this.running) {
      this.running = false;
      cancelAnimationFrame(this.raf);
    }
  }

  private loop = () => {
    if (!this.running) return;
    this.raf = requestAnimationFrame(this.loop);
    this.t += Math.min(0.05, this.clock.getDelta());
    // A slow sway rather than a full spin keeps every feature facing the viewer.
    this.pivot.rotation.y = Math.sin(this.t * 0.45) * 0.32;
    this.render();
  };

  private render() {
    if (!this.disposed) this.renderer.render(this.scene, this.camera);
  }

  dispose() {
    this.disposed = true;
    this.running = false;
    cancelAnimationFrame(this.raf);
    this.io.disconnect();
    this.ro.disconnect();
    document.removeEventListener('visibilitychange', this.onVis);
    this.bracket.dispose();
    Object.values(this.mats).forEach((m) => m.dispose());
    this.scene.environment?.dispose();
    this.scene.environment = null;
    this.renderer.forceContextLoss();
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }
}
