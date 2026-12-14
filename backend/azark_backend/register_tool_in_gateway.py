"""
Properly registers EconomicCalendarTool inside nexus/application/gateway.py
where NexusGateway initializes its canonical ToolRegistry.
"""
import pathlib

gateway_file = pathlib.Path("nexus/application/gateway.py")
content = gateway_file.read_text("utf-8")

import_stmt = "from core.tools.economic_calendar_tool import EconomicCalendarTool\n"
tool_mount = "        self.tool_registry.register(EconomicCalendarTool())\n"

modified = False

# 1. Add import statement if missing
if "EconomicCalendarTool" not in content:
    content = import_stmt + content
    modified = True

# 2. Register inside __init__ alongside other tools
if "register(EconomicCalendarTool())" not in content:
    anchor = "self.tool_registry.register(WorkspaceTool("
    if anchor in content:
        lines = content.splitlines(keepends=True)
        new_lines = []
        for line in lines:
            new_lines.append(line)
            if anchor in line:
                new_lines.append(tool_mount)
                modified = True
        content = "".join(new_lines)
    else:
        # Fallback anchor if self.tool_registry exists
        alt_anchor = "self.tool_registry.register("
        if alt_anchor in content:
            parts = content.split(alt_anchor, 1)
            content = parts[0] + tool_mount + "        " + alt_anchor + parts[1]
            modified = True
        else:
            print("[-] ToolRegistry anchor not found in gateway.py.")

if modified:
    gateway_file.write_text(content, "utf-8")
    print("[+] Successfully registered EconomicCalendarTool in nexus/application/gateway.py")
else:
    print("[!] EconomicCalendarTool already registered in gateway.py")
