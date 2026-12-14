import os
import ast
import logging
from typing import List
from nexus.domain.providers import CodeIntelligenceProvider

logger = logging.getLogger("AZARK.Adapters.LocalCodeIntelligence")

class LocalCodeIntelligenceAdapter(CodeIntelligenceProvider):
    def __init__(self, root_path: str = "."):
        self.root_path = os.path.abspath(root_path)
        logger.info(f"LocalCodeIntelligenceAdapter initialized at {self.root_path}")

    def _resolve_path(self, path: str) -> str:
        clean_path = path.lstrip("/\\")
        resolved = os.path.abspath(os.path.join(self.root_path, clean_path))
        if not resolved.startswith(self.root_path):
            raise ValueError(f"Security Error: Path traversal attempt blocked. ({path})")
        return resolved

    def get_architecture(self, path: str) -> str:
        target = self._resolve_path(path)
        if not os.path.isfile(target) or not target.endswith('.py'):
            return f"Error: Cannot parse architecture. Path is not a valid Python file: {path}"
        try:
            with open(target, 'r', encoding='utf-8') as f:
                tree = ast.parse(f.read())
            architecture = []
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef):
                    methods = [n.name for n in node.body if isinstance(n, ast.FunctionDef)]
                    architecture.append(f"Class: {node.name} (Methods: {', '.join(methods) if methods else 'None'})")
                elif isinstance(node, ast.FunctionDef) and not getattr(node, 'is_method', False):
                    architecture.append(f"Function: {node.name}")
            return "\n".join(architecture) if architecture else "No classes or functions found."
        except Exception as e:
            return f"Error parsing file: {e}"

    def find_symbol(self, name: str) -> str:
        results = []
        for root, dirs, files in os.walk(self.root_path):
            # Skip virtual environments and cache, but DO search nexus, core, api, etc.
            if 'venv' in root or '__pycache__' in root or '.git' in root or '.pytest_cache' in root:
                continue
            for file in files:
                if file.endswith('.py'):
                    file_path = os.path.join(root, file)
                    try:
                        with open(file_path, 'r', encoding='utf-8') as f:
                            content = f.read()
                            # Improved symbol search logic
                            if f"class {name}" in content or f"def {name}" in content or name in content:
                                rel_path = os.path.relpath(file_path, self.root_path)
                                # Normalize path separators for consistent testing across OS
                                rel_path = rel_path.replace("\\", "/")
                                results.append(f"Symbol '{name}' found in: {rel_path}")
                    except Exception:
                        pass
        return "\n".join(results) if results else f"Symbol '{name}' not found in the codebase."
