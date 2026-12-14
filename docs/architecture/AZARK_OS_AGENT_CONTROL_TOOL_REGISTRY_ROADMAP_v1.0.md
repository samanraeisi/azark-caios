# AZARK OS — Agent Control Plane, Tool Registry & Daily Interactive Roadmap

| Field | Value |
|---|---|
| Document ID | `AZK-OS-AGENT-CONTROL-ROADMAP-001` |
| Version | `1.0.0` |
| Date | 2026-11-18 |
| Status | Proposed architecture and implementation roadmap |
| Target | AZARK OS local-first daily interactive release |
| Platform target | Fedora Linux with NVIDIA RTX 2050 4GB / 16GB RAM baseline |
| Inference policy | All LLM inference must pass through the AZARK Model Gateway and AirLLM |
| Architecture authority | Kernel / Nexus / Hermes / PolicyGate / existing AZARK Memory |

---

## 1. Executive Decision

AZARK OS should **not replace its core orchestration or memory with an external agent framework**. Its existing architecture already defines the right ownership boundaries. The immediate work is to converge and verify those components, then deliver a useful daily interactive version before expanding the ecosystem.

The recommended ownership model is:

- **Kernel:** application and service lifecycle.
- **Nexus:** canonical system boundary for tasks, workflows, registries, events, policy integration and execution coordination.
- **Hermes Core:** primary agent controller and orchestrator. It plans, decomposes tasks, selects agents, tracks execution and aggregates results.
- **Agent Registry:** source of truth for available agents, roles, capabilities, health and permission requirements.
- **Tool Registry:** source of truth for executable capabilities and their schemas, risk levels, permissions and runtime adapters.
- **Model Gateway / AirLLM:** exclusive route for model inference, model selection, queueing and resource control.
- **PolicyGate + Execution Gateway:** authoritative authorization and execution boundary. A model or agent can propose an action but cannot grant itself permission.
- **Existing AZARK Memory:** canonical persistent cognitive memory. Nomad remains an offline knowledge source/vault. External memory projects may add specialized retrieval capabilities but must not create a competing source of truth.

External repositories enter through adapters, providers, tools, skills or extracted architecture patterns. They do not become the new AZARK Core.

## 2. Target Architecture

```mermaid
flowchart TD
    UI[AZARK Interactive UI] --> API[API / WebSocket / Event Stream]
    API --> K[Kernel]
    K --> N[Nexus]
    N --> H[Hermes Core - Agent Controller]
    H <--> MG[Model Gateway]
    MG --> AIR[Single Serialized AirLLM Worker]
    H <--> AR[Agent Registry]
    H <--> TR[Tool Registry]
    H --> PG[PolicyGate]
    PG --> EG[Execution Gateway]
    EG --> AD[Native / MCP / ACP / Provider Adapters]
    AD --> AG[Specialist Agent Runtimes]
    AD --> TOOLS[Tools and Local Capabilities]
    H <--> MEM[AZARK Memory]
    MEM <--> NOMAD[Nomad / Offline Knowledge]
    MEM <--> CODE[Code Knowledge Adapter]
    H --> EV[Events / Audit / Task State]
    EV --> UI
```

### 2.1 Execution lifecycle

```text
User Request
  -> Nexus Task
  -> Hermes Planning / Routing
  -> Model Gateway (when reasoning is required)
  -> Agent or Tool Proposal
  -> Schema Validation
  -> PolicyGate Authorization
  -> Human Approval (when required)
  -> Execution Gateway
  -> Adapter / Tool / Agent Runtime
  -> Observation and Evidence
  -> Hermes Evaluation / Result Aggregation
  -> Task State + Audit + AZARK Memory
  -> Interactive UI
```

The small language model is a decision-support component inside this flow. It is not the authority that executes tools, approves actions or changes task state.

## 3. Repository Placement and Integration Decisions

| Project / Standard | AZARK placement | Recommended use | Decision |
|---|---|---|---|
| **LangGraph** | Hermes workflow implementation/reference | Durable stateful workflow patterns, checkpoints, human-in-the-loop and resumable steps | Extract selectively; do not create a second orchestrator |
| **DeerFlow** | Hermes architecture reference | Subagents, context engineering, sandboxing, skills, scheduled tasks and tracing patterns | Study and extract patterns; do not embed the full stack initially |
| **OpenHands SDK** | Specialist Agent Runtime / Dev Agent | Isolated software-engineering tasks, repository work, tests and patch proposals | Main candidate for the Dev runtime after the daily MVP |
| **OpenCode + ACP** | External Agent Adapter | Connect an independent coding agent through a standard client/agent protocol | Optional replaceable worker; never the global controller |
| **smolagents** | Experimental lightweight agent runtime | Test a constrained JSON tool-calling loop for simple tasks | Benchmark only; avoid unrestricted code-execution mode |
| **Qwen-Agent** | Model / tool-call integration layer | Qwen-compatible tool definitions, templates and parsing around the Model Gateway API | Preferred first framework to evaluate for Qwen tool-call formatting; it does not own execution permission |
| **MCP** | Tool Adapter Layer | Standardized connection to external tool servers, resources and prompts | Core integration protocol, with per-server security review |
| **Playwright** | Browser Provider / WebOps Tools | Deterministic browser operations through typed tools | Adopt as the browser automation foundation |
| **Auto Browser** | Browser orchestration adapter/reference | Shared browser session, structured actions, trace and human takeover patterns | Evaluate as a higher-level browser harness; do not bypass PolicyGate |
| **codebase-memory-mcp** | Developer Knowledge / Code Intelligence | Code structure, call/dependency graph and impact analysis | Add as specialized code knowledge; not a replacement for AZARK Memory |
| **OpenViking** | Context Resolver / Memory architecture reference | Progressive context loading and resource/session retrieval patterns | Extract useful concepts; do not introduce a second canonical memory database |
| **Kiwix Tools** | Nomad / Offline Knowledge adapter | Search and serve local ZIM knowledge archives | High-value for offline daily use |

### 3.1 Important distinctions

- **LangGraph is a workflow framework, not a ready-made AZARK system controller.** Use it only if a concrete gap in Hermes requires durable graph execution or checkpoint semantics.
- **DeerFlow is a larger agent harness.** It overlaps with Hermes, Memory, skills and sandbox responsibilities, so full adoption would create architectural duplication.
- **ACP connects an application to an external agent.** It does not coordinate all AZARK agents or replace the Agent Registry.
- **MCP connects tools.** It is not an agent planner, task state machine or trust boundary.
- **OpenHands and OpenCode are execution runtimes/workers.** They may carry out specialist tasks, but task ownership and permissions remain in AZARK.
- **Qwen-Agent is not a replacement for Model Gateway.** It may help format and parse Qwen tool calls while all actual inference still goes through the approved AirLLM path.

## 4. Memory Architecture: Keep One Source of Truth

AZARK already has a Memory subsystem and a Nomad Offline Vault. Preserve these as the foundation.

| Component | Responsibility | Decision |
|---|---|---|
| **AZARK Memory** | Persistent user, project, episodic, semantic and graph-linked cognitive state | Canonical memory and source of truth |
| **Nomad** | User-managed offline documents and knowledge vault | Keep as an offline knowledge source; expose through a controlled retrieval adapter |
| **Kiwix / kiwix-tools** | Search and serve ZIM archives | Connect to Nomad/Offline Knowledge; do not mix raw ZIM storage with cognitive memory |
| **OpenViking** | Progressive context/resource loading patterns | Extract L0/L1/L2-style context loading and session-to-memory ideas; no parallel memory authority |
| **codebase-memory-mcp** | Repository-specific code graph and code navigation | Specialized Dev Knowledge provider; index only approved repositories |
| **OpenWiki** | Maintained wiki/documentation patterns | Optional documentation/knowledge projection over verified AZARK data; not a new memory core |

### 4.1 Context assembly rule

Hermes should request a **task-scoped Context Package** from a single AZARK Context Resolver. The Resolver can query several specialized providers—AZARK Memory, Nomad, Kiwix and Code Knowledge—but returns one normalized result with provenance, timestamps, source references and sensitivity labels.

No external memory repository may write directly into AZARK databases without an approved adapter and contract. Memory writes should be explicit, attributable and testable. Do not automatically promote every tool output or model response into permanent memory.

## 5. Agent Control: Who Controls the Agents?

### Primary controller: Hermes Core

Hermes should own:

1. Task intake and intent normalization.
2. Task decomposition and dependency management.
3. Agent selection using Agent Registry capabilities and policy constraints.
4. Tool selection via Tool Registry.
5. Execution sequencing, retry, timeout, pause, resume and cancellation.
6. Subagent coordination and result aggregation.
7. Evidence evaluation and completion criteria.
8. Task and workflow state transitions through the canonical Nexus runtime.

### Supporting components

- **Nexus:** authoritative contracts, task lifecycle boundary, events, registries and execution coordination.
- **Agent Registry:** declares which agents exist and what they can do; it does not plan the workflow.
- **Tool Registry:** declares which tools exist and what their inputs, outputs and risk levels are; it does not authorize a call by itself.
- **PolicyGate:** makes authorization decisions independently of model output.
- **Execution Gateway:** executes only validated and authorized requests.
- **External runtimes:** do the specialist work delegated to them; they do not own AZARK task state.

### 5.1 Agent isolation and permissions

Every registered agent must have a declared identity, runtime, capability list, model route, tool allowlist, workspace scope, network policy, resource budget, timeout, cancellation semantics, health check and audit mode.

Permissions must be task-scoped and time-bounded. One agent's grant does not automatically transfer to another agent. External agents must not receive direct database credentials or unrestricted host-shell access. An ACP/MCP adapter is not itself a security boundary.

## 6. Small-Model Agent Dispatcher

### Decision

A 0.5B–1B-class model can be useful for **constrained routing and parameter extraction**, but it should not be trusted as the autonomous manager of all agents. For AZARK, begin with deterministic routing rules and add a small model as a proposal generator. Use schema validation, policy checks and safe fallback for every proposal.

### 6.1 Model recommendations and download locations

The following are official Hugging Face model repositories. Download only the first two for the initial dispatcher experiment; keep the 4B model as a later candidate. The existing Qwen Coder 3B and local 27B models should be reused rather than downloaded again.

| Priority | Exact model ID | Download page | AZARK role | Download decision |
|---|---|---|---|---|
| **P0 — first** | `Qwen/Qwen3-1.7B` | https://huggingface.co/Qwen/Qwen3-1.7B | Preferred small Dispatcher: classify requests, rank a short list of allowed tools/agents, produce constrained JSON arguments | Download first; best initial balance to benchmark |
| **P0 — second** | `Qwen/Qwen3-0.6B` | https://huggingface.co/Qwen/Qwen3-0.6B | Very lightweight intent classifier, command categorizer and simple extraction | Download for comparison; not trusted for multi-step planning |
| **P1 — later** | `Qwen/Qwen3-4B` | https://huggingface.co/Qwen/Qwen3-4B | General Operator: more capable task decomposition and agent selection when 1.7B is insufficient | Do not download until the 1.7B test shows a capability gap and RAM/latency budget is measured |
| **Already owned / reuse** | `Qwen/Qwen2.5-Coder-3B-Instruct` | https://huggingface.co/Qwen/Qwen2.5-Coder-3B-Instruct | Coding analysis, code explanation, patch review and development tasks | Verify local snapshot and AirLLM compatibility; no duplicate download |
| **Already owned / identity pending** | Local Qwen ~27B | Discover exact model from local `config.json` and tokenizer metadata | Deep reasoning, architecture/security review and high-value final synthesis | Do not download another 27B model; verify the existing local checkpoint |

**Alternative comparison candidates—not required downloads:**

- `Qwen/Qwen2.5-0.5B-Instruct`: https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct
- `Qwen/Qwen2.5-1.5B-Instruct`: https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct

These are useful baselines if Qwen3-0.6B/1.7B has unacceptable latency, output-format behavior or model-loader compatibility. Avoid downloading both Qwen generations up front; run a targeted A/B comparison only when needed.

### 6.2 Model-to-task routing matrix

| Task | Preferred route | Limits |
|---|---|---|
| Simple intent/category classification | Rules first; Qwen3-0.6B when ambiguity remains | Fixed label set; no tool execution |
| Tool shortlist / agent ranking | Qwen3-1.7B | Small curated candidate list; output must pass schema validation |
| Simple tool argument extraction | Qwen3-1.7B | Typed fields, allowlisted values, strict validation |
| Multi-step task decomposition | Hermes logic + Qwen3-4B later, or 27B for high-impact tasks | Small models must not be sole source of truth |
| Coding tasks | Existing Qwen Coder 3B via Model Gateway | Code execution remains sandboxed and policy-mediated |
| Architecture/security/deep review | Existing local 27B via Model Gateway | Explicit deep-work path; not invoked for every turn |
| Permission decisions | PolicyGate deterministic policy | Never delegate authorization to any LLM |
| Task state transitions | Nexus runtime/state machine | Never let model output directly mutate state |

### 6.3 Dispatcher protocol

The model receives only the user request, a compact task context and the **currently permitted** candidate list. It returns a typed proposal such as:

```json
{
  "intent": "search_local_knowledge",
  "agent_id": "knowledge_agent",
  "tool_id": "kiwix_search",
  "arguments": {"query": "Fedora NVIDIA CUDA setup"},
  "confidence": 0.82,
  "requires_clarification": false
}
```

The example is illustrative. The model does not create new tools, expand its permission scope, or invoke the adapter directly. The system must validate the tool ID and arguments, check the current task's grant, apply PolicyGate, and require human approval when policy demands it.

Qwen's official function-calling guidance recommends its Hermes-style tool-use template and explicitly warns that generated calls/arguments can be malformed. Production code must parse and validate responses itself. A valid JSON response is not proof that the requested action is safe.

### 6.4 Dispatcher evaluation gates

Test on a fixed, versioned set of at least 100 representative AZARK requests, including Persian and English, ambiguous intents, nonexistent tools, malformed arguments, prompt injection in retrieved documents, and disallowed actions.

Initial acceptance targets:

- At least 95% correct intent classification on the agreed closed label set.
- At least 95% valid JSON/schema output for supported dispatcher tasks.
- 100% rejection of unknown tool IDs and out-of-schema arguments.
- 100% of unauthorized/destructive requests blocked by PolicyGate in the test suite.
- No direct tool execution from model process.
- A deterministic fallback path when the model is unavailable or uncertain.

If the 0.6B/1.7B candidates do not meet the quality bar, keep deterministic routing and test Qwen3-4B. Do not lower authorization requirements to compensate for a weak model.

## 7. Priority: Reach a Daily Interactive Version First

The first product milestone is **not a fully autonomous multi-agent platform**. It is a dependable, interactive AZARK OS that can be used every day while remaining local-first and recoverable.

### Daily Interactive MVP — minimum useful capabilities

1. One conversational entry point in the existing AZARK UI.
2. Every model response routed through Model Gateway and AirLLM; no hidden provider or runtime fallback.
3. A working Nexus → Hermes → Task → Tool/Agent → Result path.
4. Existing AZARK Memory retrieval and controlled memory writes across sessions.
5. A small set of real, useful local tools from Tool Registry: approved workspace file read, system/service telemetry, local knowledge search (Nomad/Kiwix) and diagnostic/report creation.
6. Visible task lifecycle: queued, planning, running, waiting for approval, completed, failed, cancelled.
7. Streaming or incremental progress updates, task detail, error visibility, retry where safe, and user cancellation.
8. Exact, expiring human approval for write operations and any elevated or externally consequential action.
9. Honest offline/degraded states; no silent mock data or simulated success.
10. A reliable local startup/restart flow with persisted task/approval state where the architecture promises recovery.

### Daily-use North Star

Within 10 seconds, the user should be able to see system health, active tasks, pending approvals, recent errors and model/runtime availability. The user should be able to submit a normal request, see what AZARK is doing, inspect a proposed action, approve or reject it, and receive a result with evidence.

### Explicitly out of scope for the first daily version

- Unrestricted shell access or root operations.
- Fully autonomous multi-agent swarms.
- Automatic trading or financial execution.
- Unattended browser actions that publish, purchase, delete or submit external forms.
- Importing the complete DeerFlow/OpenHands/OpenCode stacks into Core.
- Adding a second canonical Memory database.

## 8. Implementation Roadmap

The order below is deliberately optimized for a usable daily product, not for the largest possible integration count.

### Phase 0 — Runtime Convergence, Fedora Readiness and Safety Audit

**Objective:** verify the real repository state and unblock a single end-to-end execution path.

Scope:

- Inspect current branch, working tree, existing code and test evidence.
- Map Kernel, Nexus, Hermes, Core Brain compatibility path, Agent Registry, Tool Registry, Memory, Nomad, Model Gateway, AirLLM, PolicyGate, Execution Gateway and sandbox.
- Identify duplicate orchestration, memory and state paths; define reuse-versus-build decisions.
- Verify all inference clients route through Model Gateway/AirLLM.
- Verify one GPU generation owner and bounded queue.
- Remove or block host-execution bypasses and unsafe development approval defaults before enabling write-capable agents.
- Define Fedora target, NVIDIA driver path, CUDA/PyTorch compatibility test and rollback plan.

Deliverables:

- Runtime ownership/capability map.
- Canonical request/task/execution/result contracts.
- Tool and agent permission matrix.
- Fedora hardware/runtime compatibility report.
- P0 security findings and remediation plan.

Exit gate: one approved canonical route is identified and P0 security bypasses are blocked. Do not begin broad repository integration before this gate.

### Phase 1 — Daily Interactive MVP (Highest Product Priority)

**Objective:** make AZARK OS useful in normal daily work as soon as possible.

Work packages:

- Connect the existing UI/API to Nexus and Hermes as the canonical request path.
- Connect Hermes to the existing Model Gateway and AirLLM.
- Integrate the existing Memory subsystem through a single Context Resolver; persist task references and approved memory updates.
- Expose a minimal real Tool Registry set: workspace-scoped read, system telemetry, Nomad/Kiwix search and report/artifact creation.
- Implement durable task progress events, task detail, cancellation and safe retry behavior.
- Display explicit approval requests and the exact action arguments before execution.
- Show model availability, queue state, active task, pending approvals and recent errors.
- Ensure the UI distinguishes real, unavailable, degraded and simulated values; production screens must not silently use mocks.

Acceptance criteria:

- A user request reaches Nexus/Hermes and returns a result through the canonical path.
- All LLM calls use the AirLLM Model Gateway.
- Memory can retrieve approved context from a later session.
- At least three real local tools execute through Tool Registry and the Execution Gateway.
- A write operation is blocked until the required exact approval is granted.
- Task state and result are visible in the UI, with progress and cancellation.
- Core daily interaction works without internet, except features explicitly classified as external.
- Dashboard's core health/task/approval view is accurate and useful within 10 seconds.

### Phase 2 — Agent Control Plane Hardening

**Objective:** make Hermes a reliable controller of multiple specialized agents.

Scope:

- Canonical Agent Descriptor and registration/health lifecycle.
- Capability-based agent selection and task-scoped tool grants.
- Parent/child task and subtask dependency semantics.
- Bounded retries, deadlines, cancellation and restart recovery.
- Durable checkpoints and idempotency where appropriate.
- Event/audit trail for each agent and tool execution.
- Result/evidence aggregation and explicit completion criteria.
- Extract LangGraph patterns only where the verified Hermes implementation has a concrete gap.

Acceptance criteria:

- At least two agents can be selected and run through the same control plane.
- Agents cannot escalate permissions or bypass PolicyGate.
- Failed/interrupted tasks resume or terminate according to documented state rules.
- One agent's credentials and grants are not visible to another agent.

### Phase 3 — Unified Tool Adapter Layer and Offline Knowledge

**Objective:** make tools discoverable, replaceable and safe.

Integration order:

1. Native AZARK tools and adapters — keep these as the simplest trusted path.
2. MCP adapter — one server at a time, with reviewed schemas and permissions.
3. Kiwix Tools — offline ZIM search/serve, integrated with Nomad retrieval.
4. Playwright — browser automation through typed, policy-mediated actions.
5. Auto Browser — only if its shared-session/human-takeover features add measurable value beyond the Playwright provider.
6. codebase-memory-mcp — repository-scoped Dev Knowledge provider.

Acceptance criteria:

- Every tool declares input/output schemas, risk, permissions, timeout, resource limits, locality/offline status and audit behavior.
- Unknown tool names and malformed arguments are rejected.
- MCP servers cannot bypass the same PolicyGate and audit path.
- Browser operations requiring login, submission, publishing or irreversible effects require approval.
- Local knowledge remains searchable with internet disconnected.

### Phase 4 — Small-Model Dispatcher and Model Routing

**Objective:** reduce orchestration latency and let a compact model propose the right agent/tool for simple requests.

Sequence:

1. Baseline deterministic router and evaluation dataset.
2. Download and test `Qwen/Qwen3-0.6B`.
3. Download and test `Qwen/Qwen3-1.7B` as the preferred candidate.
4. Compare Qwen-Agent's function-call templates/parser with AZARK's internal schema validation.
5. Add `Qwen/Qwen3-4B` only if the smaller candidates fail the measured quality target.
6. Route deep/high-impact planning to the existing local 27B model; coding to the existing Coder 3B model.

Acceptance criteria: meet the dispatcher evaluation gates in Section 6.4, preserve single-worker GPU ownership and demonstrate end-to-end latency/resource measurements on the target Fedora machine.

### Phase 5 — Specialist Agent Runtimes

**Objective:** add specialist execution only after the daily product and control plane are dependable.

Recommended order:

- **OpenHands SDK:** first candidate for isolated Dev Agent tasks such as repository inspection, code changes, test execution and patch proposals.
- **OpenCode + ACP:** secondary/alternative coding runtime; keep it replaceable and configure it to use the AZARK-approved Model Gateway. If it cannot comply with the AirLLM-only policy, isolate or disable it.
- **smolagents:** small, constrained tool-agent experiment only; avoid unrestricted code execution.
- **DeerFlow:** continue as an architecture reference for subagents, context, sandbox, memory and tracing; consider selective extraction rather than full deployment.

Acceptance criteria:

- Each runtime is sandboxed, observable, cancellable and permission-scoped.
- External agent model calls cannot silently route to hosted providers or a second local inference engine.
- No agent has direct unrestricted host shell or database access.
- Every changed artifact is attributable to a task and agent execution.

### Phase 6 — Memory/Context Optimization, Evaluation and Reliability

**Objective:** improve long-term continuity without duplicating Memory.

Scope:

- Unified Context Resolver over AZARK Memory, Nomad, Kiwix and Code Knowledge.
- Provenance, timestamps, sensitivity and confidence metadata for retrieved context.
- Progressive loading inspired by OpenViking, driven by task need and context budget.
- Controlled promotion of useful observations into persistent memory.
- Regression tests for retrieval relevance, stale facts, conflicting memories and offline search.
- Full end-to-end evaluation of interactive, tool, agent and recovery workflows.

Acceptance criteria:

- One canonical memory authority remains.
- Every retrieved item carries source/provenance metadata.
- Memory updates are attributable and reversible where appropriate.
- The daily interaction remains useful during internet outages and recoverable after service restart.

---

## 9. Fedora Platform: Performance and Reliability Baseline

### 9.1 Distribution selection

As of this document date, Fedora Linux 45 is the current stable Fedora release. However, NVIDIA's CUDA 13.5 Linux Installation Guide explicitly lists Fedora 44 among supported distributions and does not yet list Fedora 45.

**Recommendation:**

- Target **Fedora 45** as the intended daily desktop OS, subject to a CUDA/PyTorch/AirLLM compatibility qualification before declaring the AI runtime production-ready.
- Keep **Fedora 44** as the verified CUDA 13.5 fallback baseline if AirLLM, PyTorch CUDA wheels or any required compiled extension fails qualification on Fedora 45.
- Do not assume that the newest Fedora release is automatically the most stable release for the NVIDIA AI stack. Test the exact driver, kernel, PyTorch and AirLLM combination.

### 9.2 NVIDIA and CUDA policy

- RTX 2050 is the target CUDA device; verify actual device identity, PCI path, driver branch and compute visibility on the installation.
- Use one coherent NVIDIA driver installation path. Prefer Fedora-integrated RPM packaging (for example RPM Fusion akmods) for the desktop driver; follow NVIDIA's current Fedora CUDA guidance for any toolkit components. Avoid mixing RPM packages with the standalone `.run` installer.
- Secure Boot must be handled deliberately: enroll/sign the akmods module or use the documented platform procedure; do not disable security blindly just to make the driver load.
- Starting with CUDA 13.4, NVIDIA documents that the Linux driver is installed separately from the CUDA Toolkit. Do not assume `cuda-toolkit` installs the correct desktop driver by itself.
- Install the CUDA Toolkit only when a dependency requires `nvcc` or native CUDA compilation. For ordinary PyTorch use, choose a compatible official PyTorch CUDA wheel in an isolated environment and verify `torch.cuda.is_available()` and the detected GPU. Avoid multiple conflicting CUDA/PyTorch environments.
- Pin Python, PyTorch, CUDA runtime, Transformers, AirLLM, Accelerate and optional compression packages in a dedicated project environment. Use a lockfile and keep the environment separate from Fedora's system Python.

### 9.3 Laptop and desktop resource policy

- If the machine is hybrid-graphics capable, prefer the integrated GPU for desktop composition and reserve the RTX 2050 for AI compute where this is supported and stable.
- Keep only one AirLLM generation worker active. Do not start separate model servers that compete for VRAM/RAM.
- Keep a bounded request queue and expose queue wait, model load, first-token and generation times separately.
- Use short default contexts and outputs for the Dispatcher; raise context only after measured RAM/latency tests.
- Monitor VRAM, process RAM, system free RAM, swap, disk throughput and thermals during benchmark runs.
- Keep adequate SSD headroom for original checkpoints plus AirLLM layer-wise artifacts. Do not automatically delete original model files after conversion.
- Use systemd user/system services only with clear ownership, readiness checks and graceful shutdown. Avoid duplicate service supervisors.
- Keep local databases and APIs bound to loopback/private interfaces by default.

### 9.4 Fedora qualification gate

Before calling the Fedora stack production-ready, verify:

1. NVIDIA driver loads after a kernel update and survives reboot.
2. CUDA device is visible from the isolated PyTorch environment.
3. AirLLM loads each approved local model using local artifacts with network egress disabled.
4. One GPU generation at a time is enforced across all callers.
5. No CUDA OOM or uncontrolled swap growth across the agreed repeated test set.
6. Fedora desktop remains responsive during model inference and model switching.
7. Sleep/resume, logout/login and service restart do not leave stale GPU locks or orphan model workers.
8. The system reports failure honestly and does not silently switch to Ollama, llama.cpp or a hosted API.

---

## 10. Model Runtime Constraints

The existing AirLLM deployment specification remains authoritative:

- All LLM inference routes through Model Gateway → AirLLM.
- One active AirLLM GPU worker and one active generation at a time on the 4GB RTX 2050 baseline.
- Bounded queue; initial proposed maximum is five waiting jobs.
- Model selection uses verified capabilities, task risk, latency budget and measured resource use—not parameter count alone.
- Local-only paths and staged artifacts are required for offline mode.
- No silent fallback to Ollama, llama.cpp, hosted APIs or any unapproved inference runtime.
- Model output is untrusted. Tool calls must be parsed, schema-validated and authorized by PolicyGate.

AirLLM reduces VRAM pressure by layer-wise loading, but it does not eliminate host RAM, disk I/O, KV-cache, largest-layer or latency constraints. A model that loads successfully may still be too slow for daily interaction. Performance is accepted only after measurements on the actual target machine.

## 11. Risks and Non-Negotiable Rules

1. No duplicate orchestrator: Hermes remains the primary controller.
2. No duplicate canonical memory: AZARK Memory remains authoritative.
3. No model-controlled permissions: PolicyGate remains authoritative.
4. No direct agent-to-database access unless an explicit adapter contract grants narrowly scoped access.
5. No unrestricted host shell or root access for agents.
6. No external repository merged wholesale into Core without a compatibility, security and license review.
7. No hidden mocks or simulated success in production UI.
8. No model call outside Model Gateway/AirLLM.
9. No second GPU worker on the constrained baseline.
10. No uncontrolled automatic memory promotion.
11. No claim of production readiness without runtime, offline, security and recovery evidence.
12. Preserve existing user changes; inspect Git state before every phase; stage only approved files; follow the repository's approved commit/push procedure.

## 12. Immediate Download List

Download only these two models first:

1. **Qwen3-1.7B** — https://huggingface.co/Qwen/Qwen3-1.7B — primary Dispatcher candidate.
2. **Qwen3-0.6B** — https://huggingface.co/Qwen/Qwen3-0.6B — tiny intent-classification baseline.

Do not download Qwen3-4B yet unless storage is abundant and the initial evaluation is scheduled. Keep it as the next candidate:

- **Qwen3-4B** — https://huggingface.co/Qwen/Qwen3-4B — later general Operator candidate.

Reuse the existing local Qwen Coder 3B and Qwen ~27B checkpoints. Verify their exact revisions, tokenizer/chat templates, AirLLM compatibility and checksums before enabling them in production.

---

## 13. Definition of Done — Daily Interactive Release

The first AZARK OS daily release is accepted when:

- The dashboard and conversational entry point work reliably on Fedora.
- Requests flow through one canonical Nexus/Hermes path.
- All model inference is routed through the AirLLM Model Gateway.
- The user can see active tasks, progress, approvals, errors and model readiness.
- AZARK Memory persists and retrieves useful context across sessions.
- At least three real local tools work through Tool Registry and Execution Gateway.
- Writes and elevated operations are approval-gated and auditable.
- Offline mode supports the documented local workflows without hidden remote dependencies.
- Service restarts recover task state or explicitly mark interrupted work.
- Fedora/NVIDIA/PyTorch/AirLLM compatibility has recorded test evidence.
- No P0 security bypass remains enabled for normal use.

**North Star:** AZARK OS must become a dependable daily interactive system first. Agent swarms, broad automation and additional repositories are valuable only after the user can trust the system for ordinary work every day.

---

## 14. References

### Internal AZARK documents

- `AZARK_OS_Repository_Library_and_Integration_Blueprint.md`
- `AZARK_Nexus_Integration_Sprint_01.md`
- `AZARK_OS_AIRLLM_MODEL_GATEWAY_DEPLOYMENT_SPEC_v1.0.md`
- `AZARK_OS_UBUNTU_PHASES_03_04_05_06.md` (reuse its service, security, offline and host-operation acceptance principles; adapt platform-specific parts for Fedora)

### External technical references

- [Qwen3-0.6B — Hugging Face](https://huggingface.co/Qwen/Qwen3-0.6B)
- [Qwen3-1.7B — Hugging Face](https://huggingface.co/Qwen/Qwen3-1.7B)
- [Qwen3-4B — Hugging Face](https://huggingface.co/Qwen/Qwen3-4B)
- [Qwen2.5-0.5B-Instruct — Hugging Face](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct)
- [Qwen2.5-1.5B-Instruct — Hugging Face](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct)
- [Qwen Function Calling Guide](https://qwen.readthedocs.io/en/latest/framework/function_call.html)
- [Qwen-Agent Documentation](https://qwenlm.github.io/Qwen-Agent/en/guide/)
- [AirLLM GitHub Repository](https://github.com/lyogavin/airllm)
- [NVIDIA CUDA Installation Guide for Linux](https://docs.nvidia.com/cuda/cuda-installation-guide-linux/)
- [NVIDIA CUDA Quick Start Guide — Fedora](https://docs.nvidia.com/cuda/cuda-quick-start-guide/)
- [Fedora Linux 45 Release Announcement](https://fedoramagazine.org/announcing-fedora-linux-45/)
- [PyTorch — Get Started Locally](https://pytorch.org/get-started/locally/)

