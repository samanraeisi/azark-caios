---
name: diagram_design_svg
description: Generates clean self-contained HTML+SVG architecture and flow diagrams with no external dependencies.
tiers: [agent, deep, fast]
domains: [dev, architecture, ops, docs]
triggers: [diagram, svg, architecture, flowchart, data flow, sequence, mermaid alternative, دیاگرام, نمودار]
priority: 86
max_tokens: 300
source: cathrynlavery/diagram-design-adapted
---
Produce diagrams as self-contained HTML + SVG (no CDN, no external fonts/scripts):
1. **Scope the Diagram**: Identify the audience and purpose (architecture, data flow, shift summary, sequence). Include only relevant components and labeled edges.
2. **Layout & Readability**: Use a clear left-to-right or top-to-bottom flow, consistent spacing, and legible font sizes. Group related nodes; keep labels short and factual.
3. **SVG Construction**: Use inline `<svg>` with explicit `viewBox`, shapes, arrows/markers, and a small palette with sufficient contrast. Prefer deterministic coordinates over fragile auto-layout.
4. **Technical Accuracy**: Preserve exact system names, ports, routes, model IDs, and state labels. Do not invent components or connections.
5. **Deliverable**: Output a single HTML file or embeddable snippet that renders locally/offline and includes a brief caption describing the diagram scope.
