#!/usr/bin/env python3
import os
import sys

EXCLUDED_DIRS = {
    ".git", ".venv", "venv", "__pycache__", "node_modules", ".next",
    ".pytest_cache", "build", "dist", ".turbo", ".idea", ".vscode",
    "coverage", "backups"
}
EXCLUDED_FILES = {".DS_Store", "Thumbs.db", "*.pyc", "*.pyo", "*.tsbuildinfo"}

CLR_DIR = "\033[38;5;51m"
CLR_FILE = "\033[38;5;250m"
CLR_TREE = "\033[38;5;60m"
CLR_HEAD = "\033[1;38;5;48m"
RESET = "\033[0m"

if os.name == "nt":
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
    except Exception:
        CLR_DIR = CLR_FILE = CLR_TREE = CLR_HEAD = RESET = ""

def render_tree(root_path, max_depth=5, current_depth=0, prefix=""):
    if current_depth >= max_depth:
        return
    try:
        entries = sorted(os.listdir(root_path))
    except (PermissionError, FileNotFoundError):
        return

    filtered = [
        e for e in entries
        if e not in EXCLUDED_DIRS and not any(e.endswith(ext.replace("*", "")) for ext in EXCLUDED_FILES)
    ]

    for index, name in enumerate(filtered):
        full_path = os.path.join(root_path, name)
        is_last = (index == len(filtered) - 1)
        connector = "└── " if is_last else "├── "
        child_prefix = "    " if is_last else "│   "

        if os.path.isdir(full_path):
            print(f"{prefix}{CLR_TREE}{connector}{CLR_DIR}{name}/{RESET}")
            render_tree(full_path, max_depth, current_depth + 1, prefix + child_prefix)
        elif current_depth < max_depth - 1:
            print(f"{prefix}{CLR_TREE}{connector}{CLR_FILE}{name}{RESET}")

if __name__ == "__main__":
    depth = 5
    target_dir = os.getcwd()

    if len(sys.argv) > 1 and sys.argv[1].strip():
        target_dir = os.path.abspath(sys.argv[1].strip())
    if len(sys.argv) > 2 and sys.argv[2].isdigit():
        depth = int(sys.argv[2])

    folder_name = os.path.basename(target_dir) or target_dir
    print(f"\n{CLR_HEAD}📁 {folder_name.upper()} ARCHITECTURE (depth={depth}){RESET}")
    print(f"{CLR_TREE}───────────────────────────────────────────────────────{RESET}")
    render_tree(target_dir, max_depth=depth)
    print(f"{CLR_TREE}───────────────────────────────────────────────────────{RESET}")
