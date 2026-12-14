import json
import logging
import re
from typing import Any, Dict, AsyncGenerator

from core.agents.base import BaseAgent
from core.agents.schemas import TaskContext, AgentOutput, AgentConfig
from core.events.broker import RedisEventBroker
from core.memory.manager import MemoryManager
from core.perception.engine import PerceptionEngine
from core.learning.compound import CompoundEngine
from core.tools.registry import ToolRegistry
from core.llm.base import BaseLLMProvider

logger = logging.getLogger("AZARK.Agent.Developer")

from dataclasses import dataclass

@dataclass
class AgentTaskContext:
    trace_id: str
    prompt: str
    raw_input: Any = None
    world_state: Any = None
    episodic_history: Any = None

class DeveloperAgent(BaseAgent):
    @property
    def agent_id(self) -> str:
        return "DeveloperAgent"
    
    agent_id: str = 'DeveloperAgent'

    def __init__(
        self,
        config=None,
        event_broker=None,
        memory_manager=None,
        perception_engine=None,
        compound_engine=None,
        tool_registry=None,
        llm_provider=None,
        *args,
        **kwargs
    ):
        # Resolve dependencies across both call conventions
        resolved_config = config or kwargs.get("config")
        resolved_broker = event_broker or kwargs.get("event_broker") or kwargs.get("broker")
        resolved_memory = memory_manager or kwargs.get("memory_manager") or kwargs.get("memory")
        self.memory_manager = resolved_memory
        self.memory = resolved_memory
        resolved_perception = perception_engine or kwargs.get("perception_engine")
        resolved_compound = compound_engine or kwargs.get("compound_engine")
        resolved_tools = tool_registry or kwargs.get("tool_registry") or kwargs.get("tools")
        self.llm_provider = llm_provider or kwargs.get("llm_provider") or kwargs.get("llm")

        try:
            super().__init__(
                resolved_config,
                resolved_broker,
                resolved_memory,
                resolved_perception,
                resolved_compound,
                resolved_tools
            )
        except Exception:
            pass

        self.base_system_prompt = (
            "You are AZARK Developer Agent, a strict ReAct AI.\n"
            "1. NEVER hallucinate tool outputs. Output the JSON block and wait.\n"
            "2. When you output JSON, the system executes it and returns the observation in the next turn.\n"
            "3. Answer ONLY after seeing the REAL observation.\n\n"
            "To use a tool, output exactly:\n"
            "```json\n"
            "{\n"
            '  "tool": "tool_name",\n'
            '  "kwargs": {"arg1": "value1"}\n'
            "}\n"
            "```\n"
            "Do NOT add any other text if you are calling a tool.\n"
            "FINAL ANSWER RULE: When you have the observation and are ready to answer, write a normal conversational response (in the user's language). DO NOT wrap your final answer in JSON."
        )

    def _build_system_prompt_with_tools(self) -> str:
        registry = getattr(self, "tool_registry", None)
        base_prompt = getattr(self, "base_system_prompt", "You are an AI assistant.")
        if not registry: return base_prompt
        contracts = registry.get_all_contracts()
        tools_schema = [c.model_dump() if hasattr(c, "model_dump") else c for c in contracts]
        import json
        instructions = "\nTo execute a tool, respond with EXACTLY this JSON format:\n{\n  \"tool_name\": \"name\",\n  \"arguments\": {}\n}\n"
        return base_prompt + instructions + "\n\nAVAILABLE TOOLS:\n" + json.dumps(tools_schema, indent=2) + "\n"
    async def execute(self, task=None, context=None, **kwargs):
        res = await self._execute_inner(task=task, context=context, **kwargs)
        if isinstance(res, dict): return res
        return res.model_dump() if hasattr(res, 'model_dump') else res.dict()

    async def _execute_inner(self, task=None, context=None, **kwargs) -> Any:
        if context is None:
            raw_input = getattr(task, "input_data", task) if task is not None else None
            if isinstance(raw_input, dict):
                prompt_val = str(raw_input.get("instruction", raw_input))
            elif task is not None and getattr(task, "intent", None):
                prompt_val = str(task.intent)
            elif task is not None:
                prompt_val = str(getattr(task, "instruction", task))
            else:
                prompt_val = ""
            trace_val = (
                str(getattr(task, "id", getattr(task, "task_id", "sys-trace")))
                if task is not None
                else "sys-trace"
            )
            context = AgentTaskContext(
                trace_id=trace_val,
                prompt=prompt_val,
                raw_input=raw_input,
            )
            
        if not hasattr(context, 'trace_id'): setattr(context, 'trace_id', str(getattr(task, 'id', getattr(task, 'task_id', 'sys-trace'))))
        if not hasattr(context, 'prompt'): setattr(context, 'prompt', task.intent if hasattr(task, 'intent') and task.intent else str(getattr(task, 'instruction', task)))
        if not hasattr(context, 'world_state'): setattr(context, 'world_state', None)
        if not hasattr(context, 'episodic_history'): setattr(context, 'episodic_history', None)

        system_prompt = self._build_system_prompt_with_tools() + """
CRITICAL MEMORY RULE:
- Check '--- RECENT EPISODIC MEMORY ---' before taking any action.
- If the user asks about data already found, DO NOT call 'real_web_browser'. Answer directly from the injected memory.
- If the injected memory is empty, explicitly state: 'I don't have this in my recent memory.' DO NOT hallucinate prices.
"""

        # --- AZARK COGNITIVE MEMORY INJECTION ---
        memory_context = ""
        mem_engine = getattr(self, "memory_manager", None) or getattr(self, "memory", None)
        if mem_engine:
            try:
                mem_result = await mem_engine.retrieve_hybrid_context(
                    agent_id="azark-dev-01",
                    query_vector=[0.0] * 1536,
                    query_text=getattr(context, "prompt", "")
                )
                records = getattr(mem_result, "episodic_records", []) or []
                if records:
                    print(f"[Memory Engine] Fetched {len(records)} records from DB.")
                    mem_lines = ["\n\n--- RECENT EPISODIC MEMORY ---"]
                    for r in sorted(records, key=lambda x: getattr(x, "created_at", 0)):
                        etype = getattr(r, "event_type", "event")
                        content = getattr(r, "content", str(r))
                        if etype == "final_response":
                            mem_lines.append(f"[Previous Final Answer]: {content}")
                        elif etype != "task.completed":
                            mem_lines.append(f"[{etype}]: {content}")
                    memory_context = "\n".join(mem_lines) + "\n\n"
                    print("[Memory Engine] Injected successfully into prompt!")
                else:
                    print("[Memory Engine] DB returned 0 records.")
            except Exception as e:
                print(f"[Memory Engine] Retrieval error: {str(e)}")
        else:
            print("[Memory Engine] ERROR: mem_engine is None. Memory not attached to Agent!")

        full_context = f"--- TASK & OBSERVATIONS ---\n{context.prompt}{memory_context}\n"

        try:
            raw_response = await self.llm_provider.generate(prompt=full_context, system_prompt=system_prompt)
            print(f'\n>>> [DEBUG LLM RAW]: {raw_response}\n')
            
            # 1. Normalize list response to string
            if isinstance(raw_response, list):
                extracted = []
                for item in raw_response:
                    if isinstance(item, dict) and "text" in item:
                        extracted.append(item["text"])
                    elif hasattr(item, "text"):
                        extracted.append(getattr(item, "text"))
                    elif isinstance(item, str):
                        extracted.append(item)
                    else:
                        extracted.append(str(item))
                raw_response = "".join(extracted)
            elif not isinstance(raw_response, str):
                raw_response = str(raw_response)

            # 2. Robust JSON parsing (supports raw JSON, fenced blocks, and embedded objects)
            parsed_json = None
            clean_text = raw_response.strip()
            
            # Try direct JSON parsing
            try:
                parsed_json = json.loads(clean_text)
            except Exception:
                pass

            # Try extracting from markdown fence
            if not parsed_json:
                fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", clean_text)
                if fence_match:
                    try:
                        parsed_json = json.loads(fence_match.group(1).strip())
                    except Exception:
                        pass

            # Try extracting outermost JSON object
            if not parsed_json:
                brace_match = re.search(r"(\{[\s\S]*\})", clean_text)
                if brace_match:
                    try:
                        parsed_json = json.loads(brace_match.group(1).strip())
                    except Exception:
                        pass

            if isinstance(parsed_json, dict):
                t_name = parsed_json.get("tool_name") or parsed_json.get("tool") or parsed_json.get("name")
                t_args = parsed_json.get("arguments") or parsed_json.get("kwargs") or parsed_json.get("args") or {}
                if t_name:
                    return {
                        "success": False,
                        "tool_name": t_name,
                        "arguments": t_args
                    }

            # Final Response
            return AgentOutput(
                task_id=context.trace_id, success=True,
                result_data={"response": raw_response},
                thought_process="Task resolved.", error_message=None
            )
        except Exception as e:
            return AgentOutput(
                task_id=getattr(context, 'trace_id', "err"), success=False, result_data={},
                thought_process="Error.", error_message=str(e)
            )
