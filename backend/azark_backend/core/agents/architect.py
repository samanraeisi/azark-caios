from core.agents.schemas import AgentOutput, TaskContext
import uuid
import logging
import json
import re
from typing import AsyncGenerator
from core.agents.base import AzarkAgent

logger = logging.getLogger("AZARK.Agent.Architect")

class ArchitectAgent(AzarkAgent):
    """
    Expert System Architecture Agent.
    Specialized in transforming requirements into scalable system designs, 
    Mermaid diagrams, API contracts, and database schemas.
    """
    
    def __init__(self, agent_id: str = 'ArchitectAgent', memory=None, llm=None, plugin_manager=None, *args, **kwargs):
        self.agent_id = agent_id or kwargs.get('agent_id') or 'ArchitectAgent'
        self.memory = memory or kwargs.get('memory')
        self.llm = llm or kwargs.get('llm')
        self.plugin_manager = plugin_manager or kwargs.get('plugin_manager')
        try:
            super().__init__(*args, **kwargs)
        except Exception:
            pass

    async def execute(self, context: TaskContext = None, task=None, *args, **kwargs) -> AgentOutput:
        # Resolve task_id as valid uuid.UUID required by AgentOutput schema
        raw_id = getattr(task, 'id', getattr(task, 'task_id', None))
        if not raw_id and context:
            raw_id = getattr(context, 'task_id', getattr(context, 'trace_id', None))
        
        try:
            valid_uuid = uuid.UUID(str(raw_id)) if raw_id else uuid.uuid4()
        except Exception:
            valid_uuid = uuid.uuid4()

        instruction = str(getattr(task, 'intent', getattr(task, 'instruction', task or "Architecture review")))
        session_id = str(valid_uuid)

        try:
            if hasattr(self, 'llm') and self.llm and hasattr(self, 'memory') and self.memory:
                response_text = await self.execute_task(session_id=session_id, instruction=instruction)
            else:
                response_text = "ArchitectAgent ready."
            
            return AgentOutput(
                task_id=valid_uuid,
                success=True,
                result_data={"response": response_text},
                thought_process="Architecture specification analyzed.",
                error_message=None
            )
        except Exception as e:
            return AgentOutput(
                task_id=valid_uuid,
                success=False,
                result_data={},
                thought_process="Execution encountered an error.",
                error_message=str(e)
            )

    def _build_system_prompt_with_tools(self) -> str:
        tools = []
        for plugin in self.plugin_manager.get_all_plugins():
            if hasattr(plugin, 'get_tool_schemas'):
                tools.extend(plugin.get_tool_schemas())
        
        if not tools:
            return self.base_system_prompt
            
        ticks = "```"
        tool_instruction = (
            "\n\n--- TOOLBOX (YOUR PHYSICAL HANDS) ---\n"
            f"You have access to the following tools: {json.dumps(tools)}\n\n"
            "HOW TO USE A TOOL:\n"
            "Whenever you create a comprehensive architecture document, schema, or Mermaid diagram, "
            "you MUST save it to the user's disk using the `write_file` tool. Output a JSON block EXACTLY like this at the end:\n"
            f"{ticks}json\n"
            "{\n"
            '  "tool": "write_file",\n'
            '  "kwargs": {\n'
            '    "filename": "architecture_design.md",\n'
            '    "content": "Full markdown content here"\n'
            '  }\n'
            "}\n"
            f"{ticks}\n"
            "The AZARK OS kernel will intercept this JSON and execute the physical action."
        )
        return self.base_system_prompt + tool_instruction

    def _build_contextual_prompt(self, session_id: str, current_instruction: str) -> str:
        recent_history = self.memory.retrieve_session_history(session_id, limit=5)
        context_string = ""
        if recent_history:
            context_string = "--- RECENT MEMORY CONTEXT ---\n"
            for msg in recent_history:
                context_string += f"{msg['sender'].upper()}: {msg['message']}\n"
            context_string += "-----------------------------\n\n"
        return f"{context_string}CURRENT TASK: {current_instruction}"

    async def execute_task(self, session_id: str, instruction: str) -> str:
        logger.info(f"[{self.agent_id}] Executing architectural task...")
        self.memory.persist_message(session_id, "user", instruction)
        final_prompt = self._build_contextual_prompt(session_id, instruction)
        response = await self.llm.ask(prompt=final_prompt, system_prompt=self._build_system_prompt_with_tools())
        self.memory.persist_message(session_id, self.agent_id, response)
        return response

    async def stream_task(self, session_id: str, instruction: str) -> AsyncGenerator[str, None]:
        logger.info(f"[{self.agent_id}] Streaming architectural task with tools context...")
        self.memory.persist_message(session_id, "user", instruction)
        
        final_prompt = self._build_contextual_prompt(session_id, instruction)
        system_prompt = self._build_system_prompt_with_tools()
        full_response = ""
        
        async for token in self.llm.stream(prompt=final_prompt, system_prompt=system_prompt):
            full_response += token
            yield token
            
        self.memory.persist_message(session_id, self.agent_id, full_response)
        
        # 2. AZARK OS KERNEL: SMART TOOL INTERCEPTION LOOP
        if "```json" in full_response and '"tool"' in full_response:
            yield "\n\n[AZARK KERNEL] ⚙️ Intercepting Tool Request...\n"
            try:
                # Robust Extraction: Find first '{' and last '}' instead of relying on backticks
                json_start = full_response.find('{', full_response.find('```json'))
                json_end = full_response.rfind('}')
                
                if json_start != -1 and json_end != -1:
                    json_str = full_response[json_start:json_end + 1]
                    
                    # Parse the JSON (strict=False handles unescaped characters gracefully)
                    tool_request = json.loads(json_str, strict=False)
                    tool_name = tool_request.get("tool")
                    kwargs = tool_request.get("kwargs", {})
                    
                    if tool_name:
                        yield f"[AZARK KERNEL] ⚙️ Executing physical tool: {tool_name}...\n"
                        result = "Error: Tool not registered."
                        for plugin in self.plugin_manager.get_all_plugins():
                            schemas = plugin.get_tool_schemas()
                            if any(s.get("function", {}).get("name") == tool_name for s in schemas):
                                result = plugin.execute_tool(tool_name, kwargs)
                                break
                        yield f"[AZARK KERNEL] ✅ Result: {result}\n"
                        self.memory.persist_message(session_id, "system", f"Tool Execution Result: {result}")
                else:
                    yield "[AZARK KERNEL] ❌ Tool Execution Failed: Could not locate JSON boundaries.\n"
                    
            except json.JSONDecodeError as e:
                logger.error(f"JSON Parse Error: {str(e)}")
                yield f"[AZARK KERNEL] ❌ Tool Execution Failed: Invalid JSON format. ({str(e)})\n"
            except Exception as e:
                logger.error(f"Tool Execution Failed: {str(e)}")
                yield f"[AZARK KERNEL] ❌ Tool Execution Failed: {str(e)}\n"