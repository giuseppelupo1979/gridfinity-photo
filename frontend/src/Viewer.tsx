import {useEffect, useRef} from "react";
import * as THREE from "three";
import {GLTFLoader} from "three/examples/jsm/loaders/GLTFLoader.js";
import {OrbitControls} from "three/examples/jsm/controls/OrbitControls.js";

type Stage = {scene: THREE.Scene; model: THREE.Object3D | null; fit: (o: THREE.Object3D) => void};

/** Vista 3D in un modulo a parte, caricato solo quando serve: la pagina del telefono
 *  non scarica più three.js (era quasi tutto il pacchetto da 864 kB).
 *  Scena, camera e controlli nascono una volta: prima venivano ricreati a ogni
 *  rigenerazione e l'inquadratura scelta dall'utente tornava all'inizio. */
export default function Viewer({data}: {data?: string}) {
  const host = useRef<HTMLDivElement>(null);
  const stage = useRef<Stage | null>(null);

  useEffect(() => {
    const el = host.current!;
    const scene = new THREE.Scene();
    scene.background = new THREE.Color("#0b1215");
    const cam = new THREE.PerspectiveCamera(42, 1, .1, 5000);
    cam.up.set(0, 0, 1);                       // i modelli hanno Z verso l'alto
    cam.position.set(120, -150, 110);
    const renderer = new THREE.WebGLRenderer({antialias: true});
    renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
    el.appendChild(renderer.domElement);
    scene.add(new THREE.HemisphereLight(0xffffff, 0x203038, 3));
    const light = new THREE.DirectionalLight(0xffffff, 3);
    light.position.set(80, -50, 160); scene.add(light);
    const grid = new THREE.GridHelper(250, 10, 0x284a51, 0x17272c);
    grid.rotation.x = Math.PI / 2; scene.add(grid);
    const controls = new OrbitControls(cam, renderer.domElement);
    controls.target.set(0, 0, 12); controls.update();
    // la finestra o il pannello cambiano dimensione: senza, il disegno resta stirato
    const resize = () => {
      const w = el.clientWidth || 1, h = el.clientHeight || 1;
      renderer.setSize(w, h); cam.aspect = w / h; cam.updateProjectionMatrix();
    };
    const observer = new ResizeObserver(resize);
    observer.observe(el); resize();
    let framed = false;
    stage.current = {scene, model: null, fit: object => {
      if (framed) return;                      // solo al primo modello: poi decide l'utente
      framed = true;
      const box = new THREE.Box3().setFromObject(object);
      const size = box.getSize(new THREE.Vector3()).length();
      const centre = box.getCenter(new THREE.Vector3());
      controls.target.copy(centre);
      cam.position.copy(centre).add(new THREE.Vector3(.55, -.7, .5).multiplyScalar(size * 1.7));
      controls.update();
    }};
    let frame = 0;
    const loop = () => { frame = requestAnimationFrame(loop); renderer.render(scene, cam); };
    loop();
    return () => {
      cancelAnimationFrame(frame); observer.disconnect(); controls.dispose();
      renderer.dispose(); el.replaceChildren(); stage.current = null;
    };
  }, []);

  useEffect(() => {
    const s = stage.current;
    if (!s) return;
    let cancelled = false;
    const drop = () => {
      if (!s.model) return;
      s.scene.remove(s.model);
      s.model.traverse(o => {
        const mesh = o as THREE.Mesh;
        if (mesh.isMesh) { mesh.geometry.dispose(); (mesh.material as THREE.Material).dispose(); }
      });
      s.model = null;
    };
    if (!data) { drop(); return; }
    const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
    new GLTFLoader().parse(bytes.buffer, "", gltf => {
      if (cancelled) return;
      gltf.scene.traverse(o => {
        if ((o as THREE.Mesh).isMesh) (o as THREE.Mesh).material =
          new THREE.MeshStandardMaterial({color: "#ec6849", roughness: .55, metalness: .05});
      });
      drop(); s.scene.add(gltf.scene); s.model = gltf.scene; s.fit(gltf.scene);
    }, console.error);
    return () => { cancelled = true; };
  }, [data]);

  return <div className="viewer" ref={host}/>;
}
