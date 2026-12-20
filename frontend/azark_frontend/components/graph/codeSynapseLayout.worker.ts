interface LayoutNodeInput {
  id: number;
  file_path: string;
}

interface LayoutInput {
  nodes: LayoutNodeInput[];
}

interface LayoutNodeOutput extends LayoutNodeInput {
  x: number;
  y: number;
  domain: string;
}

function isLayoutInput(value: unknown): value is LayoutInput {
  return (
    typeof value === "object" &&
    value !== null &&
    "nodes" in value &&
    Array.isArray(value.nodes)
  );
}

function getDomain(filePath: string): string {
  const cleanPath = filePath
    .replace(/\\/g, "/")
    .replace(/^frontend\/azark_frontend\//, "")
    .replace(/^backend\/azark_backend\//, "");
  return cleanPath.split("/")[0] || "workspace";
}

self.addEventListener("message", (event) => {
  const payload: unknown = event.data;
  if (!isLayoutInput(payload)) return;

  const groups = new Map<string, LayoutNodeInput[]>();
  for (const node of payload.nodes) {
    const domain = getDomain(node.file_path);
    const group = groups.get(domain);
    if (group) group.push(node);
    else groups.set(domain, [node]);
  }

  const domains = [...groups.keys()].sort();
  const clusterRadius = Math.max(420, domains.length * 38);
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));
  const result: LayoutNodeOutput[] = [];

  domains.forEach((domain, domainIndex) => {
    const angle = (domainIndex / Math.max(domains.length, 1)) * Math.PI * 2;
    const centerX = Math.cos(angle) * clusterRadius;
    const centerY = Math.sin(angle) * clusterRadius;
    const members = groups.get(domain) ?? [];

    members.forEach((node, memberIndex) => {
      const localRadius = 24 + Math.sqrt(memberIndex) * 8;
      const localAngle = memberIndex * goldenAngle;
      result.push({
        ...node,
        x: centerX + Math.cos(localAngle) * localRadius,
        y: centerY + Math.sin(localAngle) * localRadius,
        domain,
      });
    });
  });

  self.postMessage(result);
});
