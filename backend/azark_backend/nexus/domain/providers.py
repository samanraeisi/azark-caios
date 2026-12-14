from typing import Protocol, List, Optional

class WorkspaceProvider(Protocol):
    """
    AZARK Contract for external workspace and execution environments (e.g., OpenHands).
    Ensures the Nexus Core never couples directly to a specific third-party implementation.
    """
    
    def read_file(self, path: str) -> str:
        """Reads content from a file in the workspace."""
        ...
        
    def write_file(self, path: str, content: str) -> None:
        """Writes content to a file in the workspace."""
        ...
        
    def exec(self, command: str, timeout: Optional[float] = None) -> str:
        """Executes a shell command in the sandboxed workspace."""
        ...
        
    def list_files(self, path: str) -> List[str]:
        """Lists files and directories in the given workspace path."""
        ...

class CodeIntelligenceProvider(Protocol):
    """
    AZARK Contract for external code intelligence engines (e.g., AST parsers, LSP, codebase-memory-mcp).
    """
    def get_architecture(self, path: str) -> str:
        """Retrieves the architectural summary or AST structure of a given path/file."""
        ...
        
    def find_symbol(self, name: str) -> str:
        """Locates definitions and usages of a specific symbol (class, function, variable)."""
        ...

class BrowserProvider(Protocol):
    """
    AZARK Contract for web automation and browser interactions.
    Gates network access and enforces policy before execution.
    """
    def navigate(self, url: str) -> bool:
        """Navigates the browser to a specific URL."""
        ...
        
    def extract(self, selector: str) -> str:
        """Extracts text or attributes from a DOM element."""
        ...
        
    def click(self, selector: str) -> bool:
        """Clicks on a specific DOM element."""
        ...
        
    def close(self) -> None:
        """Terminates the browser session."""
        ...


class ContextStore(Protocol):
    """
    AZARK Contract for progressive context loading and memory retrieval.
    Inspired by OpenViking architecture (L0/L1/L2 memory hierarchy).
    """
    def resolve(self, uri: str) -> str:
        """Resolves a specific context URI to its physical or semantic location."""
        ...
        
    def list(self, uri: str) -> list:
        """Lists available context resources under a specific URI hierarchy."""
        ...
        
    def read(self, uri: str) -> str:
        """Reads the content of a resolved context resource."""
        ...
        
    def search(self, query: str, scope: str) -> list:
        """Performs a semantic search within a specific context scope."""
        ...
        
    def commit_session(self, session_data: dict) -> bool:
        """Commits session data to long-term memory."""
        ...


class TTSProvider(Protocol):
    '''
    AZARK Contract for Text-to-Speech generation.
    Ready to wrap Kokoro TTS or other local engines.
    '''
    def synthesize(self, text: str, voice: str = "default", format: str = "wav") -> bytes:
        '''Synthesizes text into audio bytes.'''
        ...

class STTProvider(Protocol):
    '''
    AZARK Contract for Speech-to-Text transcription.
    '''
    def transcribe(self, audio: bytes) -> str:
        '''Transcribes audio bytes into text.'''
        ...

class TradingCapability(Protocol):
    '''
    AZARK Contract for Trading Analysis and Decision Flow.
    Abstracts specialist roles like research, risk assessment, and technical analysis.
    '''
    def analyze_market(self, asset: str) -> str:
        '''Performs fundamental and technical analysis on an asset.'''
        ...
        
    def assess_risk(self, proposal: dict) -> bool:
        '''Evaluates a trade proposal against risk management policies.'''
        ...
        
    def produce_trade_proposal(self, asset: str) -> dict:
        '''Generates a structured trade proposal after research and risk checks.'''
        ...
