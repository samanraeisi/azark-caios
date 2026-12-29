import {
  forceCenter,
  forceCollide,
  forceLink,
  forceManyBody,
  forceSimulation,
  forceX,
  forceY,
  forceZ,
  type SimulationLinkDatum,
  type SimulationNodeDatum,
} from "d3-force-3d";

export interface Code3DWorkerNode {
  index: number;
  domain: string;
  degree: number;
}

export interface Code3DWorkerEdge {
  sourceIndex: number;
  targetIndex: number;
}

export interface Code3DWorkerInput {
  nodes: Code3DWorkerNode[];
  edges: Code3DWorkerEdge[];
  seed: number;
}

export interface DomainLayoutMeta {
  domain: string;
  nodeCount: number;
  cx: number;
  cy: number;
  cz: number;
  radius: number;
}

export interface Code3DWorkerOutput {
  positions: Float32Array;
  domains: DomainLayoutMeta[];
  boundingRadius: number;
}

interface DomainSimNode extends SimulationNodeDatum {
  id: string;
  nodeCount: number;
  radius: number;
  x: number;
  y: number;
  z: number;
}

interface DomainSimLink extends SimulationLinkDatum<DomainSimNode> {
  source: string | DomainSimNode;
  target: string | DomainSimNode;
  weight: number;
}

interface LocalSimNode extends SimulationNodeDatum {
  index: number;
  degree: number;
  targetX: number;
  targetY: number;
  targetZ: number;
  x: number;
  y: number;
  z: number;
}

interface LocalSimLink extends SimulationLinkDatum<LocalSimNode> {
  source: number | LocalSimNode;
  target: number | LocalSimNode;
  sameDomain: boolean;
}

function deterministicHash(seed: number): number {
  const x = Math.sin(seed * 127.1 + 311.7) * 43758.5453123;
  return x - Math.floor(x);
}

function isWorkerInput(value: unknown): value is Code3DWorkerInput {
  return (
    typeof value === "object" &&
    value !== null &&
    "nodes" in value &&
    "edges" in value &&
    Array.isArray((value as Code3DWorkerInput).nodes) &&
    Array.isArray((value as Code3DWorkerInput).edges)
  );
}

self.addEventListener("message", (event: MessageEvent<unknown>) => {
  const payload = event.data;
  if (!isWorkerInput(payload)) return;

  const { nodes, edges, seed } = payload;
  const nodeCount = nodes.length;
  const positions = new Float32Array(nodeCount * 3);

  if (nodeCount === 0) {
    const empty: Code3DWorkerOutput = { positions, domains: [], boundingRadius: 120 };
    self.postMessage(empty, { transfer: [positions.buffer] });
    return;
  }

  // Group nodes by domain for Stage 1 Macro Domain Topology.
  const domainGroups = new Map<string, number[]>();
  for (let i = 0; i < nodeCount; i += 1) {
    const d = nodes[i].domain;
    const grp = domainGroups.get(d);
    if (grp) grp.push(i);
    else domainGroups.set(d, [i]);
  }

  const domainNames = [...domainGroups.keys()].sort();
  const domainIndexByName = new Map<string, number>();
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));

  const domainSimNodes: DomainSimNode[] = domainNames.map((domain, idx) => {
    domainIndexByName.set(domain, idx);
    const members = domainGroups.get(domain) ?? [];
    const radius = Math.max(24, Math.min(78, 16 + Math.cbrt(members.length) * 8.6));
    const yNorm = domainNames.length <= 1 ? 0 : 1 - (idx / (domainNames.length - 1)) * 2;
    const ringR = Math.sqrt(Math.max(0, 1 - yNorm * yNorm));
    const theta = goldenAngle * idx + seed * 0.618;
    const initR = Math.max(90, domainNames.length * 16);
    return {
      id: domain,
      nodeCount: members.length,
      radius,
      x: Math.cos(theta) * ringR * initR,
      y: yNorm * initR * 0.72,
      z: Math.sin(theta) * ringR * initR,
    };
  });

  // Aggregate real cross-domain edge counts.
  const crossCounts = new Map<string, { a: string; b: string; weight: number }>();
  for (let i = 0; i < edges.length; i += 1) {
    const e = edges[i];
    if (e.sourceIndex < 0 || e.sourceIndex >= nodeCount || e.targetIndex < 0 || e.targetIndex >= nodeCount) {
      continue;
    }
    const da = nodes[e.sourceIndex].domain;
    const db = nodes[e.targetIndex].domain;
    if (da === db) continue;
    const key = da < db ? `${da}\u0000${db}` : `${db}\u0000${da}`;
    const existing = crossCounts.get(key);
    if (existing) existing.weight += 1;
    else crossCounts.set(key, { a: da < db ? da : db, b: da < db ? db : da, weight: 1 });
  }

  const domainLinks: DomainSimLink[] = [...crossCounts.values()].map((item) => ({
    source: item.a,
    target: item.b,
    weight: item.weight,
  }));

  if (domainSimNodes.length > 1) {
    const domainById = new Map(domainSimNodes.map((d) => [d.id, d]));
    const stage1 = forceSimulation<DomainSimNode>(domainSimNodes, 3)
      .force(
        "link",
        forceLink<DomainSimNode, DomainSimLink>(domainLinks)
          .id((d) => d.id)
          .distance((link) => {
            const src = typeof link.source === "string" ? domainById.get(link.source) : link.source;
            const tgt = typeof link.target === "string" ? domainById.get(link.target) : link.target;
            const base = (src?.radius ?? 30) + (tgt?.radius ?? 30);
            return base + 84 / Math.sqrt(Math.max(1, link.weight * 0.25));
          })
          .strength((link) => Math.min(0.65, 0.14 + Math.log2(link.weight + 1) * 0.08))
      )
      .force(
        "charge",
        forceManyBody<DomainSimNode>()
          .strength((d) => -280 - d.radius * 20)
          .theta(0.9)
      )
      .force(
        "collide",
        forceCollide<DomainSimNode>()
          .radius((d) => d.radius + 44)
          .iterations(3)
      )
      .force("center", forceCenter<DomainSimNode>(0, 0, 0));

    stage1.stop();
    stage1.tick(140);
  }

  // Recenter settled domain centroids around origin.
  let dmx = 0;
  let dmy = 0;
  let dmz = 0;
  for (const d of domainSimNodes) {
    dmx += d.x;
    dmy += d.y;
    dmz += d.z;
  }
  const dInv = 1 / Math.max(domainSimNodes.length, 1);
  for (const d of domainSimNodes) {
    d.x -= dmx * dInv;
    d.y -= dmy * dInv;
    d.z -= dmz * dInv;
  }

  const settledDomainByName = new Map(domainSimNodes.map((d) => [d.id, d]));

  // Stage 2: Organic intra-domain & hub settlement using d3-force-3d.
  const simNodes: LocalSimNode[] = new Array(nodeCount);
  for (const domain of domainNames) {
    const members = domainGroups.get(domain) ?? [];
    members.sort((a, b) => nodes[b].degree - nodes[a].degree);
    const center = settledDomainByName.get(domain)!;
    const spread = center.radius * 0.72;

    for (let rank = 0; rank < members.length; rank += 1) {
      const idx = members[rank];
      const frac = (rank + 0.5) / Math.max(members.length, 1);
      const r = (rank === 0 ? 0.08 : Math.pow(frac, 0.55)) * spread * (0.78 + deterministicHash(idx * 0.71) * 0.44);
      const ly = 1 - frac * 2;
      const lr = Math.sqrt(Math.max(0, 1 - ly * ly));
      const lt = goldenAngle * (rank + (domainIndexByName.get(domain) ?? 0) * 19) + seed * 1.1;

      simNodes[idx] = {
        index: idx,
        degree: nodes[idx].degree,
        targetX: center.x,
        targetY: center.y,
        targetZ: center.z,
        x: center.x + Math.cos(lt) * lr * r,
        y: center.y + ly * r * 0.86,
        z: center.z + Math.sin(lt) * lr * r,
      };
    }
  }

  // Cap Stage-2 links to intra-domain + top-degree cross links so worker finishes rapidly.
  const maxLocalLinks = 5500;
  const localLinks: LocalSimLink[] = [];
  for (let i = 0; i < edges.length && localLinks.length < maxLocalLinks; i += 1) {
    const e = edges[i];
    if (e.sourceIndex < 0 || e.sourceIndex >= nodeCount || e.targetIndex < 0 || e.targetIndex >= nodeCount) {
      continue;
    }
    const sameDomain = nodes[e.sourceIndex].domain === nodes[e.targetIndex].domain;
    if (!sameDomain && nodes[e.sourceIndex].degree < 6 && nodes[e.targetIndex].degree < 6) {
      continue;
    }
    localLinks.push({
      source: e.sourceIndex,
      target: e.targetIndex,
      sameDomain,
    });
  }

  const stage2 = forceSimulation<LocalSimNode>(simNodes, 3)
    .force(
      "link",
      forceLink<LocalSimNode, LocalSimLink>(localLinks)
        .distance((link) => (link.sameDomain ? 16 : 48))
        .strength((link) => (link.sameDomain ? 0.34 : 0.05))
        .iterations(1)
    )
    .force(
      "charge",
      forceManyBody<LocalSimNode>()
        .strength(-22)
        .distanceMax(105)
        .theta(1.15)
    )
    .force("gx", forceX<LocalSimNode>((n) => n.targetX).strength(0.18))
    .force("gy", forceY<LocalSimNode>((n) => n.targetY).strength(0.18))
    .force("gz", forceZ<LocalSimNode>((n) => n.targetZ).strength(0.18));

  if (nodeCount <= 2800) {
    stage2.force(
      "collide",
      forceCollide<LocalSimNode>()
        .radius((n) => 3.2 + Math.log2(n.degree + 1) * 0.8)
        .iterations(1)
    );
  }

  stage2.stop();
  stage2.tick(nodeCount > 4500 ? 36 : 52);

  // Recenter final coordinates around world origin and compute domain envelopes + bounding radius.
  let cxSum = 0;
  let cySum = 0;
  let czSum = 0;
  for (let i = 0; i < nodeCount; i += 1) {
    cxSum += simNodes[i].x;
    cySum += simNodes[i].y;
    czSum += simNodes[i].z;
  }
  const invN = 1 / nodeCount;
  const meanX = cxSum * invN;
  const meanY = cySum * invN;
  const meanZ = czSum * invN;

  let maxWorldR = 120;
  for (let i = 0; i < nodeCount; i += 1) {
    const x = simNodes[i].x - meanX;
    const y = simNodes[i].y - meanY;
    const z = simNodes[i].z - meanZ;
    positions[i * 3] = x;
    positions[i * 3 + 1] = y;
    positions[i * 3 + 2] = z;
    const r = Math.hypot(x, y, z);
    if (r > maxWorldR) maxWorldR = r;
  }

  const domains: DomainLayoutMeta[] = domainNames.map((domain) => {
    const members = domainGroups.get(domain) ?? [];
    let sx = 0;
    let sy = 0;
    let sz = 0;
    for (const idx of members) {
      sx += positions[idx * 3];
      sy += positions[idx * 3 + 1];
      sz += positions[idx * 3 + 2];
    }
    const cnt = Math.max(members.length, 1);
    const dcx = sx / cnt;
    const dcy = sy / cnt;
    const dcz = sz / cnt;
    const dists: number[] = [];
    for (const idx of members) {
      dists.push(
        Math.hypot(
          positions[idx * 3] - dcx,
          positions[idx * 3 + 1] - dcy,
          positions[idx * 3 + 2] - dcz
        )
      );
    }
    dists.sort((a, b) => a - b);
    const p92 = dists[Math.floor(dists.length * 0.92)] ?? 24;
    return {
      domain,
      nodeCount: members.length,
      cx: dcx,
      cy: dcy,
      cz: dcz,
      radius: Math.max(20, Math.min(95, p92 + 10)),
    };
  });

  const output: Code3DWorkerOutput = {
    positions,
    domains,
    boundingRadius: maxWorldR,
  };
  self.postMessage(output, { transfer: [positions.buffer] });
});
