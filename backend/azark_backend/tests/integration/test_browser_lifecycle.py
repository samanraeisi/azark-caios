import asyncio
from dotenv import load_dotenv
load_dotenv(".env", override=False)

from nexus.infrastructure.adapters.browser_use_adapter import BrowserUseAdapter
from core.tools.webops_tool import WebOpsTool

async def test_adapter_direct():
    print("\n--- 1. TESTING ADAPTER DIRECT EXTRACTION (https://example.com) ---")
    adapter = BrowserUseAdapter(headless=True)
    task = "Navigate to https://example.com and extract the main heading and first paragraph text."
    
    result = await adapter.execute_web_task(task, timeout_seconds=90.0)
    print("Result Success:", result.get("success"))
    print("Result Text:\n", result.get("result"))
    assert result.get("success") is True, "Adapter execution failed!"
    assert "Example Domain" in result.get("result", ""), "Expected 'Example Domain' text not found!"
    print("[+] Test 1 PASSED: Observation and extraction verified!")

def test_tool_wrapper():
    print("\n--- 2. TESTING WEBOPS TOOL WRAPPER & TOOLRESULT CONTRACT ---")
    tool = WebOpsTool()
    tool_result = tool.execute(task="Go to https://example.com and return the page title.")
    print("ToolResult Success:", tool_result.success)
    print("ToolResult Data:", tool_result.data)
    assert tool_result.success is True, "ToolResult reported failure!"
    print("[+] Test 2 PASSED: ToolResult structured contract verified!")

if __name__ == "__main__":
    asyncio.run(test_adapter_direct())
    test_tool_wrapper()
    print("\n[ALL BROWSER LIFECYCLE TESTS COMPLETED SUCCESSFULLY!]")
