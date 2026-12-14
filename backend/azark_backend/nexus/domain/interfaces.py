from typing import Protocol
from uuid import UUID

from .cognitive import Goal, Intent, Context
from .tasks import Workflow, Task
from .execution import RoutingDecision, TaskAction, TaskResult, TaskObservation, Evaluation
from .memory import Memory


class IntentEngine(Protocol):
    def detect(self, user_input: str, context: Context) -> Intent:
        ...


class ContextEngine(Protocol):
    def build(self, goal: Goal, intent: Intent) -> Context:
        ...
        
    def prune(self, context: Context, max_tokens: int) -> Context:
        """Optimizes context size to fit within LLM token limits."""
        ...


class Planner(Protocol):
    def create_plan(self, goal: Goal, context: Context) -> Workflow:
        ...

    def replan(self, graph: Workflow, evaluation: Evaluation, context: Context) -> Workflow:
        ...


class RoutingDecisionEngine(Protocol):
    def decide(self, task: Task, context: Context) -> RoutingDecision:
        ...


class ExecutionEngine(Protocol):
    async def validate(self, action: TaskAction) -> None:
        ...

    def authorize(self, action: TaskAction, context: Context) -> None:
        ...

    async def execute(self, action: TaskAction) -> TaskResult:
        ...

    def verify(self, action: TaskAction, result: TaskResult) -> bool:
        ...

    async def rollback(self, action: TaskAction) -> None:
        ...


class MemoryService(Protocol):
    def retrieve(self, query: str, context: Context, limit: int = 10) -> list[Memory]:
        ...

    def store(self, memory: Memory) -> Memory:
        ...

    def update(self, memory: Memory) -> Memory:
        ...

    def forget(self, memory_id: UUID) -> None:
        ...


class MemoryEvaluator(Protocol):
    def evaluate(self, observation: TaskObservation, context: Context) -> list[Memory]:
        ...