"""
Register Economic Calendar Tool and AEI Research Agent into server runtime.
"""
import pathlib

# 1. Register Tool in api/server.py
server_path = pathlib.Path("api/server.py")
server_code = server_path.read_text("utf-8")

tool_import = "from core.tools.economic_calendar_tool import EconomicCalendarTool\n"
tool_mount = "    tool_registry.register(EconomicCalendarTool())\n"

modified = False
if "EconomicCalendarTool" not in server_code:
    server_code = tool_import + server_code
    modified = True

if "register(EconomicCalendarTool())" not in server_code:
    target = 'tool_registry.register(WorkspaceTool(workspace_root=Path(".")))\n'
    if target in server_code:
        server_code = server_code.replace(target, target + tool_mount)
        modified = True

if modified:
    server_path.write_text(server_code, "utf-8")
    print("[+] EconomicCalendarTool registered in api/server.py")
else:
    print("[!] EconomicCalendarTool already present in api/server.py")
