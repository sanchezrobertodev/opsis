"use client";

import { OrbitControls, PerspectiveCamera } from "@react-three/drei";
import { Canvas, useLoader, useThree } from "@react-three/fiber";
import { type MutableRefObject, Suspense, useCallback, useEffect, useMemo, useState } from "react";
import * as THREE from "three";
import { OPENCV_TO_Y_UP, SparkLayer, Splat } from "@/components/three/Splat";
import { Boundary } from "@/components/ui/Boundary";

/** What the page needs from a viewer: its canvas, to grab the current view. */
export type ViewerHandle = { canvas: HTMLCanvasElement; render: () => void };

function Expose({ handleRef }: { handleRef: MutableRefObject<ViewerHandle | null> }) {
  const { gl, scene, camera } = useThree();
  useEffect(() => {
    handleRef.current = { canvas: gl.domElement, render: () => gl.render(scene, camera) };
    return () => { handleRef.current = null; };
  }, [gl, scene, camera, handleRef]);
  return null;
}

function Unloaded({ what }: { what: string }) {
  return (
    <p role="alert" className="absolute inset-0 grid place-items-center p-6 text-center text-sm text-muted">
      This {what}&rsquo;s file couldn&rsquo;t be loaded. Reload the page to try again.
    </p>
  );
}

/** Scroll to zoom by changing the lens (moving would leave the spot the world or panorama was made from). */
function useLensZoom(initial = 60) {
  const [fov, setFov] = useState(initial);
  const onWheel = useCallback((e: React.WheelEvent) => {
    setFov((f) => Math.min(100, Math.max(20, f + Math.sign(e.deltaY) * 4)));
  }, []);
  return { fov, onWheel };
}

/**
 * An explorable Gaussian-splat world, seen from where it was made (the origin). Drag to look around, right-drag
 * to move, scroll to zoom.
 */
export function WorldViewer({ url, handleRef, onReady }: {
  url: string; handleRef: MutableRefObject<ViewerHandle | null>; onReady?: () => void;
}) {
  const { fov, onWheel } = useLensZoom();
  const [state, setState] = useState<"loading" | "loaded" | "failed">("loading");
  const ready = useCallback(() => { setState("loaded"); onReady?.(); }, [onReady]);
  const fail = useCallback(() => setState("failed"), []);
  return (
    <div className="relative h-full w-full" onWheel={onWheel}>
      <Canvas gl={{ preserveDrawingBuffer: true, antialias: false }} dpr={[1, 2]}>
        <color attach="background" args={["#0d0e10"]} />
        <PerspectiveCamera makeDefault position={[0, 0, 0.01]} fov={fov} near={0.01} far={1000} />
        <OrbitControls makeDefault target={[0, 0, 0]} enableZoom={false} rotateSpeed={-0.35} enableDamping={false} />
        <SparkLayer />
        <group rotation={OPENCV_TO_Y_UP}>
          <Splat key={url} url={url} onLoad={ready} onFail={fail} />
        </group>
        <Expose handleRef={handleRef} />
      </Canvas>
      {state === "loading" && <p className="pointer-events-none absolute inset-0 grid place-items-center text-sm text-muted">Loading the world…</p>}
      {state === "failed" && <Unloaded what="world" />}
    </div>
  );
}

function PanoSphere({ url, onReady }: { url: string; onReady?: () => void }) {
  // the API is another origin: its sign-in cookie goes along only with use-credentials
  const loaded = useLoader(THREE.TextureLoader, url, (l) => { l.setCrossOrigin("use-credentials"); });
  const texture = useMemo(() => {
    const t = loaded.clone(); // the loader's copy is shared by its cache, so the colour space goes on our own
    t.colorSpace = THREE.SRGBColorSpace;
    return t;
  }, [loaded]);
  useEffect(() => () => texture.dispose(), [texture]);
  useEffect(() => { onReady?.(); }, [texture, onReady]);
  return (
    // seen from inside, so the sphere is mirrored to read the right way round
    <mesh scale={[-1, 1, 1]}>
      <sphereGeometry args={[50, 96, 48]} />
      <meshBasicMaterial map={texture} side={THREE.BackSide} toneMapped={false} />
    </mesh>
  );
}

/** A 360 panorama from its centre. Drag to look around, scroll to zoom. */
export function PanoViewer({ url, handleRef, onReady }: {
  url: string; handleRef: MutableRefObject<ViewerHandle | null>; onReady?: () => void;
}) {
  const { fov, onWheel } = useLensZoom(70);
  return (
    <div className="relative h-full w-full" onWheel={onWheel}>
      <Boundary key={url} fallback={<Unloaded what="panorama" />}>
        <Canvas gl={{ preserveDrawingBuffer: true }} dpr={[1, 2]}>
          <PerspectiveCamera makeDefault position={[0, 0, 0.01]} fov={fov} near={0.1} far={200} />
          <OrbitControls makeDefault target={[0, 0, 0]} enableZoom={false} enablePan={false} rotateSpeed={-0.35}
                         enableDamping={false} />
          <Suspense fallback={null}><PanoSphere url={url} onReady={onReady} /></Suspense>
          <Expose handleRef={handleRef} />
        </Canvas>
      </Boundary>
    </div>
  );
}
