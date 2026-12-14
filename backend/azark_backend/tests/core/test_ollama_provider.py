import pytest
import json
from core.llm.manager import LLMManager
from core.llm.providers.ollama import OllamaProvider

@pytest.mark.asyncio
async def test_live_ollama_connection_and_json_formatting():
    """
    Live integration test to ensure the OS can communicate with the local 
    Ollama instance and successfully force JSON mode.
    NOTE: This test requires Ollama to be installed, running, and the 'llama3.2' model pulled.
    """
    # 1. Initialize the Gateway and the local provider
    manager = LLMManager()
    local_provider = OllamaProvider(model="qwen2.5:7b")
    manager.set_provider(local_provider)
    
    # 2. Instruct the model to return a structured JSON response
    prompt = "Create a JSON object describing a fictional coding agent. It must have 'name' and 'role' keys."
    system_prompt = "You are a machine that only outputs raw, valid JSON."
    
    # 3. Execute the request
    response = await manager.ask(prompt=prompt, system_prompt=system_prompt, json_mode=True)
    
    # 4. Validate the response is parsable and correctly structured
    try:
        parsed_data = json.loads(response)
        assert "name" in parsed_data
        assert "role" in parsed_data
    except json.JSONDecodeError:
        pytest.fail(f"LLM did not return a valid JSON string. Raw output: {response}")