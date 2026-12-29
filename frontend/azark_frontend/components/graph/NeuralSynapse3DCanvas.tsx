"use client";

import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { EffectComposer } from "three/examples/jsm/postprocessing/EffectComposer.js";
import { RenderPass } from "three/examples/jsm/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "three/examples/jsm/postprocessing/UnrealBloomPass.js";
import { OutputPass } from "three/examples/jsm/postprocessing/OutputPass.js";
import type {
  CodebaseGraphNode,
  CodebaseGraphResponse,
} from "@/services/codebaseGraphApi";
import { getCodebaseDomain } from "@/components/graph/codeSynapseHelpers";
import type {
  Code3DWorkerInput,
  Code3DWorkerOutput,
  DomainLayoutMeta,
} from "@/components/graph/codeSynapse3dLayout.worker";
import type { ExecutionStageId } from "@/components/graph/waterfallHelpers";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { buildCodeConceptScene } from "@/components/graph/scenes/codeConceptBuilders";
import { buildMlConceptScene } from "@/components/graph/scenes/mlConceptBuilders";
import {
  MAX_PROJECTED_LABELS,
  STAGE_TO_ML_LAYER,
  disposeObjectTree,
  readThemePalette,
  sanitizeCodeGraph,
  type CameraPreset,
  type CodeConceptId,
  type MlConceptId,
  type MlLayerInfo,
  type Neural3DMode,
  type ProjectedLabelCandidate,
  type SceneController,
  type ThemePalette,
} from "@/components/graph/scenes/types";

export type {
  Neural3DMode,
  CameraPreset,
  MlConceptId,
  CodeConceptId,
  MlLayerInfo,
} from "@/components/graph/scenes/types";

export interface NeuralSynapse3DCanvasProps {
  mode: Neural3DMode;
  mlConcept?: MlConceptId;
  codeConcept?: CodeConceptId;
  data?: CodebaseGraphResponse | null;
  selectedNode?: CodebaseGraphNode | null;
  onSelectNode?: (node: CodebaseGraphNode) => void;
  onClearSelection?: () => void;
  onHoverNode?: (candidate: ProjectedLabelCandidate | null) => void;
  visibleNodeTypes: string[];
  visibleEdgeTypes: string[];
  showLabels: boolean;
  showBuiltins: boolean;
  layoutVersion: number;
  cameraResetVersion: number;
  cameraPreset?: CameraPreset;
  cameraPresetVersion?: number;
  cameraPresetNonce?: number;
  isOrbitActive?: boolean;
  mlPulseVersion: number;
  livePulseEnabled?: boolean;
  liveStage?: ExecutionStageId | null;
  liveStageVersion?: number;
  zenMode?: boolean;
  onMlLayerSelect?: (layer: MlLayerInfo | null) => void;
}

interface CameraTween {
  startTime: number;
  duration: number;
  fromPos: THREE.Vector3;
  toPos: THREE.Vector3;
  fromTarget: THREE.Vector3;
  toTarget: THREE.Vector3;
}

interface CachedCodeLayout {
  data: CodebaseGraphResponse;
  layoutVersion: number;
  showBuiltins: boolean;
  layout: Code3DWorkerOutput;
}

const DARK_EXPOSURE = 1.04;
const DARK_BLOOM_STRENGTH = 0.22;
const DARK_BLOOM_RADIUS = 0.2;
const DARK_BLOOM_THRESHOLD = 0.78;
const DARK_GALAXY_FOG_DENSITY = 0.0005;
const ORBIT_AUTO_ROTATE_SPEED = 0.85;
const ORBIT_IDLE_RESUME_MS = 2500;

function prefersReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
  );
}

function computeFastInitialLayout(
  data: CodebaseGraphResponse,
  layoutVersion: number
): Code3DWorkerOutput {
  const nodeCount = data.nodes.length;
  const positions = new Float32Array(nodeCount * 3);
  const groups = new Map<string, number[]>();
  for (let i = 0; i < nodeCount; i += 1) {
    const domain = getCodebaseDomain(data.nodes[i].file_path);
    const group = groups.get(domain);
    if (group) group.push(i);
    else groups.set(domain, [i]);
  }
  const names = [...groups.keys()].sort();
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));
  const macroR = Math.max(120, names.length * 16);
  const domains: DomainLayoutMeta[] = [];
  let maxR = 140;

  names.forEach((domain, di) => {
    const yNorm = names.length <= 1 ? 0 : 1 - (di / (names.length - 1)) * 2;
    const rr = Math.sqrt(Math.max(0, 1 - yNorm * yNorm));
    const th = goldenAngle * di + layoutVersion * 0.618;
    const cx = Math.cos(th) * rr * macroR;
    const cy = yNorm * macroR * 0.72;
    const cz = Math.sin(th) * rr * macroR;
    const members = groups.get(domain) ?? [];
    const radius = Math.max(24, Math.min(72, 16 + Math.cbrt(members.length) * 8));

    members.forEach((idx, rank) => {
      const frac = (rank + 0.5) / Math.max(members.length, 1);
      const lr = Math.pow(frac, 0.55) * radius * 0.7;
      const ly = 1 - frac * 2;
      const lring = Math.sqrt(Math.max(0, 1 - ly * ly));
      const lt = goldenAngle * (rank + di * 13);
      const x = cx + Math.cos(lt) * lring * lr;
      const y = cy + ly * lr * 0.85;
      const z = cz + Math.sin(lt) * lring * lr;
      positions[idx * 3] = x;
      positions[idx * 3 + 1] = y;
      positions[idx * 3 + 2] = z;
      const d = Math.hypot(x, y, z);
      if (d > maxR) maxR = d;
    });

    domains.push({ domain, nodeCount: members.length, cx, cy, cz, radius });
  });

  return { positions, domains, boundingRadius: maxR };
}

function resolveSceneFog(
  palette: ThemePalette,
  mode: Neural3DMode,
  codeConcept: CodeConceptId
): THREE.FogExp2 | null {
  return palette.isDark && mode === "code3d" && codeConcept === "constellation"
    ? new THREE.FogExp2(palette.backdrop.getHex(), DARK_GALAXY_FOG_DENSITY)
    : null;
}

export default function NeuralSynapse3DCanvas({
  mode,
  mlConcept = "transformer",
  codeConcept = "constellation",
  data,
  selectedNode,
  onSelectNode,
  onClearSelection,
  onHoverNode,
  visibleNodeTypes,
  visibleEdgeTypes,
  showLabels,
  showBuiltins,
  layoutVersion,
  cameraResetVersion,
  cameraPreset = "orbit",
  cameraPresetVersion = 0,
  cameraPresetNonce = 0,
  isOrbitActive,
  mlPulseVersion,
  livePulseEnabled,
  liveStage = null,
  liveStageVersion = 0,
  zenMode = false,
  onMlLayerSelect,
}: NeuralSynapse3DCanvasProps) {
  const { locale, isRtl } = useAzarkLocale();
  const isFa = locale === "fa";
  const codeShowBuiltins = mode === "code3d" ? showBuiltins : false;
  const resolvedLivePulseEnabled = livePulseEnabled ?? liveStage !== null;
  const resolvedOrbitActive = isOrbitActive ?? cameraPreset === "orbit";

  const containerRef = useRef<HTMLDivElement | null>(null);
  const labelLayerRef = useRef<HTMLDivElement | null>(null);
  const labelPoolRef = useRef<HTMLSpanElement[]>([]);

  const rendererRef = useRef<THREE.WebGLRenderer | null>(null);
  const composerRef = useRef<EffectComposer | null>(null);
  const bloomPassRef = useRef<UnrealBloomPass | null>(null);
  const sceneRef = useRef<THREE.Scene | null>(null);
  const cameraRef = useRef<THREE.PerspectiveCamera | null>(null);
  const controlsRef = useRef<OrbitControls | null>(null);
  const activeSceneRef = useRef<SceneController | null>(null);
  const paletteRef = useRef<ThemePalette | null>(null);
  const cameraTweenRef = useRef<CameraTween | null>(null);
  const layoutWorkerRef = useRef<Worker | null>(null);
  const cachedLayoutRef = useRef<CachedCodeLayout | null>(null);
  const sceneEpochRef = useRef(0);

  const cascadeStartRef = useRef(0);
  const waveStartRef = useRef(0);
  const waveTargetedRef = useRef<number | null>(null);
  const hoverCandidateRef = useRef<ProjectedLabelCandidate | null>(null);
  const lastSelectedNodeIdRef = useRef<number | null>(null);
  const lastPulseVersionRef = useRef<number>(mlPulseVersion);
  const lastCameraResetVersionRef = useRef<number>(cameraResetVersion);
  const lastCameraPresetVersionRef = useRef<number>(cameraPresetVersion);
  const lastCameraPresetNonceRef = useRef<number>(cameraPresetNonce);
  const orbitResumeTimerRef = useRef<number | null>(null);

  const modeRef = useRef<Neural3DMode>(mode);
  const codeConceptRef = useRef<CodeConceptId>(codeConcept);
  const mlConceptRef = useRef<MlConceptId>(mlConcept);
  const cameraPresetRef = useRef<CameraPreset>(cameraPreset);
  const activeMlLayerRef = useRef<MlLayerInfo | null>(null);
  const onSelectNodeRef = useRef(onSelectNode);
  const onClearSelectionRef = useRef(onClearSelection);
  const onHoverNodeRef = useRef(onHoverNode);
  const onMlLayerSelectRef = useRef(onMlLayerSelect);
  const showLabelsRef = useRef(showLabels);
  const isRtlRef = useRef(isRtl);
  const isFaRef = useRef(isFa);
  const zenModeRef = useRef(zenMode);
  const liveStageRef = useRef<ExecutionStageId | null>(liveStage);
  const livePulseEnabledRef = useRef<boolean>(resolvedLivePulseEnabled);
  const orbitActiveRef = useRef<boolean>(resolvedOrbitActive);

  const filtersRef = useRef({
    visibleNodeTypes: new Set(visibleNodeTypes),
    visibleEdgeTypes: new Set(visibleEdgeTypes),
    showBuiltins,
    selectedNodeId: selectedNode?.id ?? null,
  });

  const [hostReady, setHostReady] = useState(false);
  const [canvasError, setCanvasError] = useState<string | null>(null);
  const [activeMlLayer, setActiveMlLayer] = useState<MlLayerInfo | null>(null);

  // Keep latest runtime refs and forward filter/selection changes to the active controller.
  useEffect(() => {
    modeRef.current = mode;
    codeConceptRef.current = codeConcept;
    mlConceptRef.current = mlConcept;
    cameraPresetRef.current = cameraPreset;
    onSelectNodeRef.current = onSelectNode;
    onClearSelectionRef.current = onClearSelection;
    onHoverNodeRef.current = onHoverNode;
    onMlLayerSelectRef.current = onMlLayerSelect;
    showLabelsRef.current = showLabels;
    isRtlRef.current = isRtl;
    isFaRef.current = isFa;
    zenModeRef.current = zenMode;
    liveStageRef.current = liveStage;
    livePulseEnabledRef.current = resolvedLivePulseEnabled;
    orbitActiveRef.current = resolvedOrbitActive;

    const nextSelectedId = selectedNode?.id ?? null;
    filtersRef.current = {
      visibleNodeTypes: new Set(visibleNodeTypes),
      visibleEdgeTypes: new Set(visibleEdgeTypes),
      showBuiltins,
      selectedNodeId: nextSelectedId,
    };

    const controls = controlsRef.current;
    if (controls && nextSelectedId === null && activeMlLayerRef.current === null) {
      const shouldOrbit =
        resolvedOrbitActive && cameraPreset === "orbit" && !prefersReducedMotion();
      controls.autoRotate = shouldOrbit;
      controls.autoRotateSpeed = shouldOrbit ? ORBIT_AUTO_ROTATE_SPEED : 0;
    }

    const activeScene = activeSceneRef.current;
    const camera = cameraRef.current;
    if (mode === "code3d" && activeScene) {
      activeScene.onFilterChange?.({
        visibleNodeTypes: filtersRef.current.visibleNodeTypes,
        visibleEdgeTypes: filtersRef.current.visibleEdgeTypes,
        showBuiltins,
        selectedNodeId: nextSelectedId,
        liveStage,
        livePulseEnabled: resolvedLivePulseEnabled,
      });

      const prevSelectedId = lastSelectedNodeIdRef.current;
      lastSelectedNodeIdRef.current = nextSelectedId;

      if (resolvedLivePulseEnabled && liveStage && nextSelectedId === null) {
        cascadeStartRef.current = performance.now();
      }

      if (nextSelectedId !== prevSelectedId && camera && controls) {
        const reduced = prefersReducedMotion();
        if (nextSelectedId !== null) {
          const customView = activeScene.getFocusCameraView?.(
            nextSelectedId,
            camera.position,
            isRtlRef.current
          );
          const targetPos = activeScene.getNodeWorldPosition?.(nextSelectedId);
          if (customView) {
            cascadeStartRef.current = performance.now();
            controls.autoRotate = false;
            controls.minDistance = customView.minDistance;
            controls.maxDistance = Math.max(controls.maxDistance, customView.maxDistance);
            if (reduced) {
              camera.position.copy(customView.position);
              controls.target.copy(customView.target);
              controls.update();
            } else {
              cameraTweenRef.current = {
                startTime: performance.now(),
                duration: 680,
                fromPos: camera.position.clone(),
                toPos: customView.position,
                fromTarget: controls.target.clone(),
                toTarget: customView.target,
              };
            }
          } else if (targetPos) {
            cascadeStartRef.current = performance.now();
            controls.autoRotate = false;
            const dir = camera.position.clone().sub(targetPos).normalize();
            if (dir.lengthSq() < 0.01) dir.set(0.35, 0.25, 0.9).normalize();
            const sideOffset = isRtlRef.current ? -18 : 18;
            const offsetTarget = targetPos.clone().add(new THREE.Vector3(sideOffset, 0, 0));
            const flyDist = Math.min(125, Math.max(58, activeScene.boundingRadius * 0.35));
            const camPos = offsetTarget.clone().add(dir.multiplyScalar(flyDist));
            if (reduced) {
              camera.position.copy(camPos);
              controls.target.copy(offsetTarget);
              controls.update();
            } else {
              cameraTweenRef.current = {
                startTime: performance.now(),
                duration: 650,
                fromPos: camera.position.clone(),
                toPos: camPos,
                fromTarget: controls.target.clone(),
                toTarget: offsetTarget,
              };
            }
          }
        } else {
          controls.autoRotate = orbitActiveRef.current && !reduced;
          if (reduced) {
            camera.position.copy(activeScene.defaultCamera.position);
            controls.target.copy(activeScene.defaultCamera.target);
            controls.update();
          } else {
            cameraTweenRef.current = {
              startTime: performance.now(),
              duration: 650,
              fromPos: camera.position.clone(),
              toPos: activeScene.defaultCamera.position.clone(),
              fromTarget: controls.target.clone(),
              toTarget: activeScene.defaultCamera.target.clone(),
            };
          }
        }
      }
    } else if (mode !== "code3d") {
      lastSelectedNodeIdRef.current = null;
    }
  }, [
    cameraPreset,
    codeConcept,
    isFa,
    isRtl,
    liveStage,
    mlConcept,
    mode,
    onClearSelection,
    onHoverNode,
    onMlLayerSelect,
    onSelectNode,
    resolvedLivePulseEnabled,
    resolvedOrbitActive,
    selectedNode,
    showBuiltins,
    showLabels,
    visibleEdgeTypes,
    visibleNodeTypes,
    zenMode,
  ]);

  // Propagate live WebSocket execution stage pulses to the active scene.
  useEffect(() => {
    if (!resolvedLivePulseEnabled || !liveStage) return;
    const now = performance.now();
    if (mode === "ml3d") {
      const targetNorm = STAGE_TO_ML_LAYER[liveStage] / 4;
      waveTargetedRef.current = targetNorm;
      waveStartRef.current = now;
      activeSceneRef.current?.triggerPulse?.(targetNorm, now);
    } else {
      cascadeStartRef.current = now;
      activeSceneRef.current?.triggerPulse?.(null, now);
    }
  }, [liveStage, liveStageVersion, mode, resolvedLivePulseEnabled]);

  // Manual forward pass trigger in ML mode.
  useEffect(() => {
    if (mlPulseVersion === lastPulseVersionRef.current) return;
    lastPulseVersionRef.current = mlPulseVersion;
    if (mode !== "ml3d") return;
    const now = performance.now();
    waveTargetedRef.current = null;
    waveStartRef.current = now;
    activeSceneRef.current?.triggerPulse?.(null, now);
  }, [mlPulseVersion, mode]);

  // Apply camera presets and reset requests whenever explicitly triggered (even same preset).
  useEffect(() => {
    const resetChanged = cameraResetVersion !== lastCameraResetVersionRef.current;
    const presetVersionChanged = cameraPresetVersion !== lastCameraPresetVersionRef.current;
    const presetNonceChanged = cameraPresetNonce !== lastCameraPresetNonceRef.current;
    lastCameraResetVersionRef.current = cameraResetVersion;
    lastCameraPresetVersionRef.current = cameraPresetVersion;
    lastCameraPresetNonceRef.current = cameraPresetNonce;
    if (!resetChanged && !presetVersionChanged && !presetNonceChanged) return;

    if (orbitResumeTimerRef.current !== null) {
      window.clearTimeout(orbitResumeTimerRef.current);
      orbitResumeTimerRef.current = null;
    }

    const camera = cameraRef.current;
    const controls = controlsRef.current;
    const activeScene = activeSceneRef.current;
    if (!camera || !controls || !activeScene) return;

    const targetPreset: CameraPreset = resetChanged && !presetVersionChanged && !presetNonceChanged
      ? "wide"
      : cameraPreset;
    cameraPresetRef.current = targetPreset;
    orbitActiveRef.current = targetPreset === "orbit";

    const view = activeScene.getCameraPreset(targetPreset);
    controls.minDistance = view.minDistance;
    controls.maxDistance = view.maxDistance;
    const shouldOrbit = targetPreset === "orbit" && !prefersReducedMotion();
    controls.autoRotate = shouldOrbit;
    controls.autoRotateSpeed = shouldOrbit ? ORBIT_AUTO_ROTATE_SPEED : 0;

    if (prefersReducedMotion()) {
      camera.position.copy(view.position);
      controls.target.copy(view.target);
      controls.update();
    } else {
      cameraTweenRef.current = {
        startTime: performance.now(),
        duration: 650,
        fromPos: camera.position.clone(),
        toPos: view.position.clone(),
        fromTarget: controls.target.clone(),
        toTarget: view.target.clone(),
      };
    }

    activeMlLayerRef.current = null;
    const resetTimer = window.setTimeout(() => {
      setActiveMlLayer(null);
      onMlLayerSelectRef.current?.(null);
    }, 0);
    return () => window.clearTimeout(resetTimer);
  }, [cameraPreset, cameraPresetNonce, cameraPresetVersion, cameraResetVersion]);

  // WebGL2 host lifecycle: renderer, composer, observers, label pool, rAF loop, and hard teardown.
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    let rafId = 0;
    let disposed = false;
    let resizeObserver: ResizeObserver | null = null;
    let themeObserver: MutationObserver | null = null;
    let pointerDownPos: { x: number; y: number } | null = null;
    let isPointerDown = false;
    let readyTimer: number | null = null;
    let errorTimer: number | null = null;

    const palette = readThemePalette();
    paletteRef.current = palette;

    const width = Math.max(container.clientWidth, 1);
    const height = Math.max(container.clientHeight, 1);

    let renderer: THREE.WebGLRenderer | null = null;
    let composer: EffectComposer | null = null;
    let renderPass: RenderPass | null = null;
    let bloomPass: UnrealBloomPass | null = null;
    let outputPass: OutputPass | null = null;
    let controls: OrbitControls | null = null;
    let scene: THREE.Scene | null = null;
    let camera: THREE.PerspectiveCamera | null = null;

    const raycaster = new THREE.Raycaster();
    const projVec = new THREE.Vector3();

    const terminateWorker = () => {
      if (layoutWorkerRef.current) {
        layoutWorkerRef.current.terminate();
        layoutWorkerRef.current = null;
      }
    };

    const disposeActiveScene = () => {
      const current = activeSceneRef.current;
      if (current) {
        if (scene) scene.remove(current.group);
        try {
          current.dispose();
        } catch {
          // Ensure host teardown continues even if a scene resource is already disposed.
        }
        activeSceneRef.current = null;
      }
      hoverCandidateRef.current = null;
      onHoverNodeRef.current?.(null);
    };

    const clearOrbitResumeTimer = () => {
      if (orbitResumeTimerRef.current !== null) {
        window.clearTimeout(orbitResumeTimerRef.current);
        orbitResumeTimerRef.current = null;
      }
    };

    const shouldAutoRotate = () =>
      orbitActiveRef.current &&
      cameraPresetRef.current === "orbit" &&
      !prefersReducedMotion() &&
      filtersRef.current.selectedNodeId === null &&
      activeMlLayerRef.current === null;

    const scheduleOrbitResume = () => {
      clearOrbitResumeTimer();
      if (!shouldAutoRotate()) return;
      orbitResumeTimerRef.current = window.setTimeout(() => {
        orbitResumeTimerRef.current = null;
        if (!disposed && controls && shouldAutoRotate()) {
          controls.autoRotate = true;
          controls.autoRotateSpeed = ORBIT_AUTO_ROTATE_SPEED;
        }
      }, ORBIT_IDLE_RESUME_MS);
    };

    const onControlsStart = () => {
      clearOrbitResumeTimer();
      cameraTweenRef.current = null;
      if (controls) controls.autoRotate = false;
    };

    const onControlsEnd = () => {
      scheduleOrbitResume();
    };

    const onUserInteract = () => {
      clearOrbitResumeTimer();
      cameraTweenRef.current = null;
      if (controls) controls.autoRotate = false;
      scheduleOrbitResume();
    };

    const onPointerDown = (event: PointerEvent) => {
      isPointerDown = true;
      pointerDownPos = { x: event.clientX, y: event.clientY };
      cameraTweenRef.current = null;
      hoverCandidateRef.current = null;
      onHoverNodeRef.current?.(null);
    };

    const onPointerMove = (event: PointerEvent) => {
      if (isPointerDown || !renderer || !camera) return;
      const activeScene = activeSceneRef.current;
      if (!activeScene?.onPointerHover || !showLabelsRef.current || zenModeRef.current) {
        if (hoverCandidateRef.current) {
          hoverCandidateRef.current = null;
          onHoverNodeRef.current?.(null);
        }
        return;
      }
      const rect = renderer.domElement.getBoundingClientRect();
      const candidate = activeScene.onPointerHover(
        event.clientX,
        event.clientY,
        rect,
        camera,
        raycaster
      );
      hoverCandidateRef.current = candidate;
      onHoverNodeRef.current?.(candidate);
    };

    const onPointerLeave = () => {
      isPointerDown = false;
      pointerDownPos = null;
      if (hoverCandidateRef.current) {
        hoverCandidateRef.current = null;
        onHoverNodeRef.current?.(null);
      }
    };

    const flyToPoint = (target: THREE.Vector3, distance: number, duration: number) => {
      if (!camera || !controls) return;
      const dir = camera.position.clone().sub(target).normalize();
      if (dir.lengthSq() < 0.01) dir.set(0.35, 0.25, 0.9).normalize();
      const camPos = target.clone().addScaledVector(dir, distance);
      controls.autoRotate = false;
      if (prefersReducedMotion()) {
        camera.position.copy(camPos);
        controls.target.copy(target);
        controls.update();
      } else {
        cameraTweenRef.current = {
          startTime: performance.now(),
          duration,
          fromPos: camera.position.clone(),
          toPos: camPos,
          fromTarget: controls.target.clone(),
          toTarget: target.clone(),
        };
      }
    };

    const onDoubleClick = (event: MouseEvent) => {
      const activeScene = activeSceneRef.current;
      if (!activeScene?.onPointerPick || !renderer || !camera) return;
      const rect = renderer.domElement.getBoundingClientRect();
      const picked = activeScene.onPointerPick(
        event.clientX,
        event.clientY,
        rect,
        camera,
        raycaster
      );
      if (!picked || picked.kind === "none") return;
      if (picked.kind === "code" && picked.codeNode) {
        onSelectNodeRef.current?.(picked.codeNode);
        if (picked.focusPosition) {
          flyToPoint(
            picked.focusPosition,
            picked.focusDistance ?? Math.min(72, activeScene.boundingRadius * 0.22),
            720
          );
        }
      } else if (picked.kind === "ml" && picked.mlLayer) {
        activeMlLayerRef.current = picked.mlLayer;
        setActiveMlLayer(picked.mlLayer);
        onMlLayerSelectRef.current?.(picked.mlLayer);
        if (picked.focusPosition) {
          flyToPoint(picked.focusPosition, picked.focusDistance ?? 150, 620);
        }
      }
    };

    const onPointerUp = (event: PointerEvent) => {
      isPointerDown = false;
      if (!pointerDownPos || !renderer || !camera) return;
      const dx = event.clientX - pointerDownPos.x;
      const dy = event.clientY - pointerDownPos.y;
      pointerDownPos = null;
      if (dx * dx + dy * dy > 25) return;

      const activeScene = activeSceneRef.current;
      if (!activeScene?.onPointerPick) return;
      const rect = renderer.domElement.getBoundingClientRect();
      const picked = activeScene.onPointerPick(
        event.clientX,
        event.clientY,
        rect,
        camera,
        raycaster
      );

      if (modeRef.current === "code3d") {
        if (picked?.kind === "code" && picked.codeNode) {
          onSelectNodeRef.current?.(picked.codeNode);
        } else if (filtersRef.current.selectedNodeId !== null) {
          onClearSelectionRef.current?.();
        }
      } else {
        if (picked?.kind === "ml" && picked.mlLayer) {
          activeMlLayerRef.current = picked.mlLayer;
          clearOrbitResumeTimer();
          if (controls) controls.autoRotate = false;
          setActiveMlLayer(picked.mlLayer);
          onMlLayerSelectRef.current?.(picked.mlLayer);
          if (picked.focusPosition) {
            flyToPoint(picked.focusPosition, picked.focusDistance ?? 150, 620);
          }
        } else {
          activeMlLayerRef.current = null;
          setActiveMlLayer(null);
          onMlLayerSelectRef.current?.(null);
          scheduleOrbitResume();
        }
      }
    };

    const disposeAll = () => {
      if (disposed) return;
      disposed = true;
      terminateWorker();
      clearOrbitResumeTimer();

      if (rafId) {
        window.cancelAnimationFrame(rafId);
        rafId = 0;
      }
      if (readyTimer !== null) {
        window.clearTimeout(readyTimer);
        readyTimer = null;
      }
      if (errorTimer !== null) {
        window.clearTimeout(errorTimer);
        errorTimer = null;
      }

      resizeObserver?.disconnect();
      themeObserver?.disconnect();

      if (controls) {
        controls.removeEventListener("start", onControlsStart);
        controls.removeEventListener("end", onControlsEnd);
      }

      if (renderer?.domElement) {
        renderer.domElement.removeEventListener("pointerdown", onPointerDown);
        renderer.domElement.removeEventListener("pointermove", onPointerMove);
        renderer.domElement.removeEventListener("pointerleave", onPointerLeave);
        renderer.domElement.removeEventListener("pointerup", onPointerUp);
        renderer.domElement.removeEventListener("dblclick", onDoubleClick);
        renderer.domElement.removeEventListener("wheel", onUserInteract);
      }

      disposeActiveScene();

      if (scene) {
        scene.fog = null;
        disposeObjectTree(scene);
        scene.clear();
      }

      try {
        renderPass?.dispose();
      } catch {
        // Ignore pass disposal errors during teardown.
      }
      try {
        bloomPass?.dispose();
      } catch {
        // Ignore pass disposal errors during teardown.
      }
      try {
        outputPass?.dispose();
      } catch {
        // Ignore pass disposal errors during teardown.
      }
      try {
        composer?.renderTarget1.dispose();
        composer?.renderTarget2.dispose();
        composer?.dispose();
      } catch {
        // Ignore composer teardown errors.
      }
      try {
        controls?.dispose();
      } catch {
        // Ignore control disposal failures during unmount.
      }

      if (renderer) {
        const gl = renderer.getContext();
        const canvas = renderer.domElement;
        try {
          renderer.dispose();
        } catch {
          // Ignore renderer teardown errors.
        }
        try {
          renderer.forceContextLoss();
        } catch {
          // Ignore context loss errors.
        }
        try {
          gl?.getExtension("WEBGL_lose_context")?.loseContext();
        } catch {
          // Ignore extension teardown errors.
        }
        canvas.parentElement?.removeChild(canvas);
      }

      rendererRef.current = null;
      composerRef.current = null;
      bloomPassRef.current = null;
      sceneRef.current = null;
      cameraRef.current = null;
      controlsRef.current = null;
      activeSceneRef.current = null;
      cachedLayoutRef.current = null;
      cameraTweenRef.current = null;
      labelPoolRef.current = [];
      if (labelLayerRef.current) {
        labelLayerRef.current.replaceChildren();
      }
    };

    try {
      scene = new THREE.Scene();
      scene.background = palette.backdrop.clone();
      scene.fog = resolveSceneFog(palette, modeRef.current, codeConceptRef.current);

      camera = new THREE.PerspectiveCamera(48, width / height, 1.0, 5200);
      renderer = new THREE.WebGLRenderer({
        antialias: true,
        powerPreference: "high-performance",
        alpha: false,
      });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.setSize(width, height, false);
      renderer.outputColorSpace = THREE.SRGBColorSpace;
      renderer.toneMapping = palette.isDark
        ? THREE.ACESFilmicToneMapping
        : THREE.NoToneMapping;
      renderer.toneMappingExposure = palette.isDark ? DARK_EXPOSURE : 1.0;
      renderer.domElement.style.width = "100%";
      renderer.domElement.style.height = "100%";
      renderer.domElement.style.display = "block";
      container.appendChild(renderer.domElement);

      controls = new OrbitControls(camera, renderer.domElement);
      controls.enableDamping = true;
      controls.dampingFactor = 0.06;
      controls.autoRotate =
        orbitActiveRef.current && cameraPresetRef.current === "orbit" && !prefersReducedMotion();
      controls.autoRotateSpeed = ORBIT_AUTO_ROTATE_SPEED;
      controls.minDistance = 12;
      controls.maxDistance = 1200;

      controls.addEventListener("start", onControlsStart);
      controls.addEventListener("end", onControlsEnd);

      renderer.domElement.addEventListener("pointerdown", onPointerDown);
      renderer.domElement.addEventListener("pointermove", onPointerMove, { passive: true });
      renderer.domElement.addEventListener("pointerleave", onPointerLeave);
      renderer.domElement.addEventListener("pointerup", onPointerUp);
      renderer.domElement.addEventListener("dblclick", onDoubleClick);
      renderer.domElement.addEventListener("wheel", onUserInteract, { passive: true });

      composer = new EffectComposer(renderer);
      renderPass = new RenderPass(scene, camera);
      bloomPass = new UnrealBloomPass(
        new THREE.Vector2(width, height),
        palette.isDark ? DARK_BLOOM_STRENGTH : 0.0,
        DARK_BLOOM_RADIUS,
        DARK_BLOOM_THRESHOLD
      );
      outputPass = new OutputPass();
      composer.addPass(renderPass);
      composer.addPass(bloomPass);
      composer.addPass(outputPass);

      sceneRef.current = scene;
      cameraRef.current = camera;
      rendererRef.current = renderer;
      composerRef.current = composer;
      bloomPassRef.current = bloomPass;
      controlsRef.current = controls;

      const labelLayer = labelLayerRef.current;
      if (labelLayer) {
        labelLayer.replaceChildren();
        const pool: HTMLSpanElement[] = [];
        for (let i = 0; i < MAX_PROJECTED_LABELS; i += 1) {
          const span = document.createElement("span");
          span.className =
            "pointer-events-none absolute items-center gap-1.5 select-none whitespace-nowrap rounded-md border px-2 py-0.5 font-mono text-[10px] leading-tight will-change-transform";
          span.style.left = "0px";
          span.style.top = "0px";
          span.style.display = "none";
          span.style.transform = "translate3d(-9999px, -9999px, 0)";
          const dot = document.createElement("span");
          dot.setAttribute("aria-hidden", "true");
          dot.style.width = "6px";
          dot.style.height = "6px";
          dot.style.borderRadius = "9999px";
          dot.style.flexShrink = "0";
          const textNode = document.createElement("span");
          textNode.setAttribute("dir", "auto");
          span.appendChild(dot);
          span.appendChild(textNode);
          labelLayer.appendChild(span);
          pool.push(span);
        }
        labelPoolRef.current = pool;
      }

      resizeObserver = new ResizeObserver(() => {
        if (disposed || !renderer || !camera || !composer || !container) return;
        const w = Math.max(container.clientWidth, 1);
        const h = Math.max(container.clientHeight, 1);
        const pr = Math.min(window.devicePixelRatio || 1, 2);
        camera.aspect = w / h;
        camera.updateProjectionMatrix();
        renderer.setSize(w, h, false);
        composer.setSize(w, h);
        bloomPass?.setSize(w, h);
        activeSceneRef.current?.onResize?.(w, h, pr);
      });
      resizeObserver.observe(container);

      themeObserver = new MutationObserver(() => {
        if (disposed || !scene || !renderer || !bloomPass) return;
        const nextPalette = readThemePalette();
        paletteRef.current = nextPalette;
        scene.background = nextPalette.backdrop.clone();
        scene.fog = resolveSceneFog(nextPalette, modeRef.current, codeConceptRef.current);
        renderer.toneMapping = nextPalette.isDark
          ? THREE.ACESFilmicToneMapping
          : THREE.NoToneMapping;
        renderer.toneMappingExposure = nextPalette.isDark ? DARK_EXPOSURE : 1.0;
        bloomPass.strength = nextPalette.isDark ? DARK_BLOOM_STRENGTH : 0.0;
        bloomPass.radius = DARK_BLOOM_RADIUS;
        bloomPass.threshold = DARK_BLOOM_THRESHOLD;
        activeSceneRef.current?.applyTheme(nextPalette);
      });
      themeObserver.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ["class", "style", "data-theme"],
      });

      const updateProjectedLabels = (
        w: number,
        h: number,
        candidates: ProjectedLabelCandidate[]
      ) => {
        const pool = labelPoolRef.current;
        if (!pool.length) return;
        const activePalette = paletteRef.current ?? palette;

        const hideAll = () => {
          for (let i = 0; i < pool.length; i += 1) {
            pool[i].style.display = "none";
          }
        };

        if (!showLabelsRef.current || !camera || candidates.length === 0) {
          hideAll();
          return;
        }

        const occupied: Array<{ x1: number; y1: number; x2: number; y2: number }> = [];
        let poolIdx = 0;

        for (let i = 0; i < candidates.length && poolIdx < pool.length; i += 1) {
          const cand = candidates[i];
          projVec.copy(cand.pos).project(camera);
          if (projVec.z < -1 || projVec.z > 1) continue;
          let sx = (projVec.x * 0.5 + 0.5) * w;
          let sy = (-projVec.y * 0.5 + 0.5) * h;

          if (cand.clampToViewport || modeRef.current === "ml3d") {
            sx = Math.min(w - 68, Math.max(68, sx));
            sy = Math.min(h - 18, Math.max(34, sy));
          } else if (sx < 24 || sx > w - 24 || sy < 14 || sy > h - 14) {
            continue;
          }

          const labelText = cand.sub ? `${cand.text} · ${cand.sub}` : cand.text;
          const estW = Math.min(230, Math.max(58, labelText.length * 6.5 + 26));
          const estH = 22;
          // Generous collision padding prevents overlapping labels in both Focus and mid-zoom views.
          const padX = modeRef.current === "code3d" ? 14 : 6;
          const padY = modeRef.current === "code3d" ? 10 : 6;
          const box = {
            x1: sx - estW * 0.5 - padX,
            y1: sy - estH - 8 - padY,
            x2: sx + estW * 0.5 + padX,
            y2: sy - 8 + padY,
          };

          let collides = false;
          for (let j = 0; j < occupied.length; j += 1) {
            const o = occupied[j];
            if (box.x1 < o.x2 && box.x2 > o.x1 && box.y1 < o.y2 && box.y2 > o.y1) {
              collides = true;
              break;
            }
          }
          if (collides && !cand.alwaysKeep) continue;
          occupied.push(box);

          const el = pool[poolIdx++];
          const dotEl = el.firstChild as HTMLSpanElement | null;
          const textEl = el.lastChild as HTMLSpanElement | null;
          if (dotEl) dotEl.style.backgroundColor = cand.tint;
          if (textEl) textEl.textContent = labelText;
          el.style.display = "inline-flex";
          el.style.backgroundColor = activePalette.isDark ? activePalette.surfaceBg : "#ffffff";
          el.style.borderColor = cand.isFocus
            ? cand.tint
            : activePalette.isDark
              ? activePalette.borderCss
              : "#cbd5e1";
          el.style.color = activePalette.isDark
            ? cand.isFocus
              ? activePalette.textPrimary
              : activePalette.textSecondary
            : "#0f172a";
          el.style.boxShadow = activePalette.isDark
            ? "0 1px 2px rgba(0, 0, 0, 0.25)"
            : "0 1px 3px rgba(15, 23, 42, 0.08)";
          el.style.fontWeight = cand.isFocus || modeRef.current === "ml3d" ? "600" : "500";
          el.style.maxWidth = "230px";
          el.style.overflow = "hidden";
          el.style.textOverflow = "ellipsis";
          el.style.transform = `translate3d(${Math.round(sx)}px, ${Math.round(sy - 8)}px, 0) translate(-50%, -100%)`;
        }

        for (let i = poolIdx; i < pool.length; i += 1) {
          pool[i].style.display = "none";
        }
      };

      const startClock = performance.now();
      let lastFrameMs = startClock;

      const animate = (now: number) => {
        if (disposed || !composer || !camera || !controls || !container) return;
        const dt = Math.min(0.1, Math.max(0.001, (now - lastFrameMs) * 0.001));
        lastFrameMs = now;
        const elapsed = (now - startClock) * 0.001;

        const tween = cameraTweenRef.current;
        if (tween) {
          const rawT = Math.min(1, (now - tween.startTime) / tween.duration);
          const eased = 1 - Math.pow(1 - rawT, 3);
          camera.position.lerpVectors(tween.fromPos, tween.toPos, eased);
          controls.target.lerpVectors(tween.fromTarget, tween.toTarget, eased);
          if (rawT >= 1) cameraTweenRef.current = null;
        }

        controls.update();
        const activeScene = activeSceneRef.current;
        const vw = Math.max(container.clientWidth, 1);
        const vh = Math.max(container.clientHeight, 1);

        if (activeScene) {
          const runtimeState = {
            camDist: camera.position.distanceTo(controls.target),
            camera,
            controlsTarget: controls.target,
            viewportWidth: vw,
            viewportHeight: vh,
            pixelRatio: Math.min(window.devicePixelRatio || 1, 2),
            isFa: isFaRef.current,
            zenMode: zenModeRef.current,
            showLabels: showLabelsRef.current,
            livePulseEnabled: livePulseEnabledRef.current,
            liveStage: liveStageRef.current,
            selectedNodeId: filtersRef.current.selectedNodeId,
            visibleNodeTypes: filtersRef.current.visibleNodeTypes,
            visibleEdgeTypes: filtersRef.current.visibleEdgeTypes,
            showBuiltins: filtersRef.current.showBuiltins,
            waveStartMs: waveStartRef.current,
            waveTargetedNorm: waveTargetedRef.current,
            cascadeStartMs: cascadeStartRef.current,
            nowMs: now,
          };

          activeScene.update(dt, elapsed, runtimeState);
          composer.render();

          const baseLabels = activeScene.getProjectedLabels(runtimeState);
          const hoverCand = hoverCandidateRef.current;
          const shouldShowHover =
            hoverCand !== null &&
            !(modeRef.current === "ml3d" && zenModeRef.current) &&
            !baseLabels.some(
              (item) =>
                item.text === hoverCand.text &&
                item.pos.distanceToSquared(hoverCand.pos) < 0.01
            );
          const labels = shouldShowHover
            ? [{ ...hoverCand, isFocus: true, alwaysKeep: true }, ...baseLabels]
            : baseLabels;
          updateProjectedLabels(vw, vh, labels);
        } else {
          composer.render();
          updateProjectedLabels(vw, vh, []);
        }

        rafId = window.requestAnimationFrame(animate);
      };

      rafId = window.requestAnimationFrame(animate);
      readyTimer = window.setTimeout(() => {
        if (!disposed) {
          setCanvasError(null);
          setHostReady(true);
        }
      }, 0);
    } catch (err) {
      const msg =
        err instanceof Error
          ? err.message
          : "Unable to initialize the 3D WebGL2 renderer.";
      errorTimer = window.setTimeout(() => {
        if (!disposed) setCanvasError(msg);
      }, 0);
    }

    return () => {
      setHostReady(false);
      disposeAll();
    };
  }, []);

  // Scene swap effect: cleanly disposes the previous concept before mounting the next one.
  useEffect(() => {
    if (!hostReady) return;
    const scene = sceneRef.current;
    const camera = cameraRef.current;
    const controls = controlsRef.current;
    const container = containerRef.current;
    const renderer = rendererRef.current;
    const bloomPass = bloomPassRef.current;
    if (!scene || !camera || !controls || !container || !renderer) return;

    const epoch = sceneEpochRef.current + 1;
    sceneEpochRef.current = epoch;

    const stopWorker = () => {
      if (layoutWorkerRef.current) {
        layoutWorkerRef.current.terminate();
        layoutWorkerRef.current = null;
      }
    };

    const clearCurrentScene = () => {
      const prev = activeSceneRef.current;
      if (prev) {
        scene.remove(prev.group);
        try {
          prev.dispose();
        } catch {
          // Proceed cleanly so VRAM refs are always cleared.
        }
        activeSceneRef.current = null;
      }
      hoverCandidateRef.current = null;
      cameraTweenRef.current = null;
      onHoverNodeRef.current?.(null);
    };

    if (orbitResumeTimerRef.current !== null) {
      window.clearTimeout(orbitResumeTimerRef.current);
      orbitResumeTimerRef.current = null;
    }
    activeMlLayerRef.current = null;
    stopWorker();
    clearCurrentScene();

    const palette = readThemePalette();
    paletteRef.current = palette;
    scene.background = palette.backdrop.clone();
    scene.fog = resolveSceneFog(palette, mode, codeConcept);
    renderer.toneMapping = palette.isDark
      ? THREE.ACESFilmicToneMapping
      : THREE.NoToneMapping;
    renderer.toneMappingExposure = palette.isDark ? DARK_EXPOSURE : 1.0;
    if (bloomPass) {
      bloomPass.strength = palette.isDark ? DARK_BLOOM_STRENGTH : 0.0;
      bloomPass.radius = DARK_BLOOM_RADIUS;
      bloomPass.threshold = DARK_BLOOM_THRESHOLD;
    }

    const clearMlTimer = window.setTimeout(() => {
      if (sceneEpochRef.current === epoch) {
        setActiveMlLayer(null);
      }
    }, 0);

    const applyCameraView = (controller: SceneController, smooth: boolean) => {
      const view = controller.defaultCamera;
      controls.minDistance = view.minDistance;
      controls.maxDistance = view.maxDistance;
      const shouldOrbit =
        filtersRef.current.selectedNodeId === null &&
        orbitActiveRef.current &&
        cameraPresetRef.current === "orbit" &&
        !prefersReducedMotion();
      controls.autoRotate = shouldOrbit;
      controls.autoRotateSpeed = ORBIT_AUTO_ROTATE_SPEED;

      if (smooth && !prefersReducedMotion()) {
        cameraTweenRef.current = {
          startTime: performance.now(),
          duration: 520,
          fromPos: camera.position.clone(),
          toPos: view.position.clone(),
          fromTarget: controls.target.clone(),
          toTarget: view.target.clone(),
        };
      } else {
        camera.position.copy(view.position);
        controls.target.copy(view.target);
        controls.update();
      }
    };

    if (mode === "ml3d") {
      const vw = Math.max(container.clientWidth, 1);
      const vh = Math.max(container.clientHeight, 1);
      const pr = Math.min(window.devicePixelRatio || 1, 2);

      const controller = buildMlConceptScene(mlConcept, {
        palette,
        viewportWidth: vw,
        viewportHeight: vh,
        pixelRatio: pr,
        onMlLayerSelect: (layer) => {
          activeMlLayerRef.current = layer;
          setActiveMlLayer(layer);
          onMlLayerSelectRef.current?.(layer);
        },
      });
      scene.add(controller.group);
      activeSceneRef.current = controller;
      applyCameraView(controller, false);

      const now = performance.now();
      waveTargetedRef.current = null;
      waveStartRef.current = now;
      controller.triggerPulse?.(null, now);
    } else if (data && data.nodes.length > 0) {
      // Defensively strip builtins and external super-sinks before layout and scene build.
      const cleanData = sanitizeCodeGraph(data, codeShowBuiltins);
      if (cleanData.nodes.length > 0) {
        const mountCodeScene = (layout: Code3DWorkerOutput, smoothCamera: boolean) => {
          if (sceneEpochRef.current !== epoch) return;
          clearCurrentScene();

          const livePalette = paletteRef.current ?? palette;
          const vw = Math.max(container.clientWidth, 1);
          const vh = Math.max(container.clientHeight, 1);
          const pr = Math.min(window.devicePixelRatio || 1, 2);

          const controller = buildCodeConceptScene(codeConcept, {
            data: cleanData,
            layout,
            palette: livePalette,
            viewportWidth: vw,
            viewportHeight: vh,
            pixelRatio: pr,
            visibleNodeTypes: filtersRef.current.visibleNodeTypes,
            visibleEdgeTypes: filtersRef.current.visibleEdgeTypes,
            showBuiltins: filtersRef.current.showBuiltins,
            selectedNodeId: filtersRef.current.selectedNodeId,
            liveStage: liveStageRef.current,
            livePulseEnabled: livePulseEnabledRef.current,
          });
          scene.add(controller.group);
          activeSceneRef.current = controller;

          if (
            filtersRef.current.selectedNodeId !== null ||
            (livePulseEnabledRef.current && liveStageRef.current)
          ) {
            cascadeStartRef.current = performance.now();
          }

          const selectedId = filtersRef.current.selectedNodeId;
          if (selectedId === null) {
            applyCameraView(controller, smoothCamera);
          } else {
            controls.minDistance = controller.defaultCamera.minDistance;
            controls.maxDistance = controller.defaultCamera.maxDistance;
            const focusPos = controller.getNodeWorldPosition?.(selectedId);
            if (focusPos) {
              const dir = camera.position.clone().sub(focusPos).normalize();
              if (dir.lengthSq() < 0.01) dir.set(0.35, 0.25, 0.9).normalize();
              const sideOffset = isRtlRef.current ? -18 : 18;
              const offsetTarget = focusPos.clone().add(new THREE.Vector3(sideOffset, 0, 0));
              const flyDist = Math.min(125, Math.max(58, controller.boundingRadius * 0.35));
              const camPos = offsetTarget.clone().add(dir.multiplyScalar(flyDist));
              controls.autoRotate = false;
              if (smoothCamera && !prefersReducedMotion()) {
                cameraTweenRef.current = {
                  startTime: performance.now(),
                  duration: 520,
                  fromPos: camera.position.clone(),
                  toPos: camPos,
                  fromTarget: controls.target.clone(),
                  toTarget: offsetTarget,
                };
              } else {
                camera.position.copy(camPos);
                controls.target.copy(offsetTarget);
                controls.update();
              }
            }
          }
        };

        const cached = cachedLayoutRef.current;
        if (
          cached &&
          cached.data === data &&
          cached.layoutVersion === layoutVersion &&
          cached.showBuiltins === codeShowBuiltins
        ) {
          mountCodeScene(cached.layout, false);
        } else {
          const initialLayout = computeFastInitialLayout(cleanData, layoutVersion);
          mountCodeScene(initialLayout, false);

          try {
            const worker = new Worker(
              new URL("./codeSynapse3dLayout.worker.ts", import.meta.url),
              { type: "module" }
            );
            layoutWorkerRef.current = worker;

            const idMap = new Map<number, number>();
            const workerNodes = cleanData.nodes.map((node, index) => {
              idMap.set(node.id, index);
              return {
                index,
                domain: getCodebaseDomain(node.file_path),
                degree: node.degree,
              };
            });
            const workerEdges = cleanData.edges.flatMap((edge) => {
              const s = idMap.get(edge.source);
              const t = idMap.get(edge.target);
              return s !== undefined && t !== undefined && s !== t
                ? [{ sourceIndex: s, targetIndex: t }]
                : [];
            });

            worker.onmessage = (event: MessageEvent<Code3DWorkerOutput>) => {
              if (sceneEpochRef.current !== epoch) {
                stopWorker();
                return;
              }
              if (event.data?.positions?.length === cleanData.nodes.length * 3) {
                cachedLayoutRef.current = {
                  data,
                  layoutVersion,
                  showBuiltins: codeShowBuiltins,
                  layout: event.data,
                };
                mountCodeScene(event.data, true);
              }
              // Terminate immediately once settled coordinates are committed.
              stopWorker();
            };
            worker.onerror = () => {
              stopWorker();
            };

            const msg: Code3DWorkerInput = {
              nodes: workerNodes,
              edges: workerEdges,
              seed: layoutVersion + 1,
            };
            worker.postMessage(msg);
          } catch {
            // Keep lightweight initial layout if Web Worker creation is restricted.
          }
        }
      }
    }

    return () => {
      window.clearTimeout(clearMlTimer);
      stopWorker();
      clearCurrentScene();
    };
  }, [codeConcept, codeShowBuiltins, data, hostReady, layoutVersion, mlConcept, mode]);

  return (
    <div className="relative h-full min-h-0 min-w-0 flex-1 overflow-hidden bg-canvas">
      <div ref={containerRef} className="h-full w-full" />
      <div
        ref={labelLayerRef}
        dir="ltr"
        className="pointer-events-none absolute inset-0 z-20 overflow-hidden"
      />

      {!zenMode && mode === "code3d" && selectedNode && !canvasError && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute bottom-3 start-3 z-20 flex items-center gap-3 rounded-md border border-border-subtle bg-popover px-2.5 py-1.5 font-mono text-[10px] text-foreground shadow-sm"
        >
          <span className="flex items-center gap-1.5">
            <span className="size-2 rounded-full bg-[var(--chart-2)]" />
            <span>{isFa ? "ورودی" : "Incoming"}</span>
          </span>
          <span className="flex items-center gap-1.5">
            <span className="size-2 rounded-full bg-primary" />
            <span>{isFa ? "خروجی" : "Outgoing"}</span>
          </span>
          <span className="flex items-center gap-1.5">
            <span className="size-2 rounded-full bg-[var(--accent-secondary)]" />
            <span>{isFa ? "دوطرفه" : "Mutual"}</span>
          </span>
        </div>
      )}

      {!zenMode && mode === "ml3d" && activeMlLayer && !canvasError && (
        <div className="absolute bottom-3 start-3 z-20 max-w-xs rounded-lg border border-border-strong bg-popover p-3 text-popover-foreground shadow-[var(--az-shadow-menu)]">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-xs font-semibold text-foreground">
              {isFa ? activeMlLayer.nameFa : activeMlLayer.name}
            </h3>
            <span className="rounded border border-border-subtle bg-surface px-1.5 py-0.5 font-mono text-[10px] text-primary tabular-nums">
              {activeMlLayer.neuronCount}
            </span>
          </div>
          <p className="mt-0.5 font-mono text-[10px] text-muted-foreground">
            {isFa ? activeMlLayer.subtitleFa : activeMlLayer.subtitle}
          </p>
          <p className="mt-2 text-[11px] leading-relaxed text-foreground">
            {isFa ? activeMlLayer.roleFa : activeMlLayer.role}
          </p>
        </div>
      )}

      {canvasError && (
        <div
          role="alert"
          className="absolute inset-x-3 top-3 z-20 rounded-md border border-destructive/40 bg-popover px-3 py-2 text-sm text-foreground shadow-sm"
        >
          {canvasError}
        </div>
      )}
    </div>
  );
}
