from typing import List
from uuid import UUID

from nexus.domain.memory import Memory
from nexus.domain.cognitive import Context
from nexus.infrastructure.persistence.models import NexusMemoryModel


class DjangoMemoryRepository:
    """
    Concrete implementation of the MemoryService Protocol using Django ORM.
    Acts as an anti-corruption layer, translating between Django's Active Record 
    and the pure Python Domain models.
    """

    def retrieve(self, query: str, context: Context, limit: int = 10) -> List[Memory]:
        """Retrieves domain memories from the Django database."""
        # Simple fallback for MVP (Querying the subject field)
        qs = NexusMemoryModel.objects.filter(
            user_id=context.user_id,
            subject__icontains=query
        ).order_by('-importance', '-confidence')[:limit]
        
        return [self._to_domain(model) for model in qs]

    def store(self, memory: Memory) -> Memory:
        """Stores a pure domain Memory object into the Django database."""
        model = NexusMemoryModel.objects.create(
            id=memory.id,
            user_id=memory.user_id,
            memory_type=memory.type,
            subject=memory.subject,
            content=memory.content,
            confidence=memory.confidence,
            importance=memory.importance,
            source=memory.source,
            valid_from=memory.valid_from,
            valid_until=memory.valid_until
        )
        return self._to_domain(model)

    def update(self, memory: Memory) -> Memory:
        """Updates an existing database record using a domain Memory object."""
        NexusMemoryModel.objects.filter(id=memory.id).update(
            subject=memory.subject,
            content=memory.content,
            confidence=memory.confidence,
            importance=memory.importance
        )
        return memory

    def forget(self, memory_id: UUID) -> None:
        """Deletes a memory record from the database."""
        NexusMemoryModel.objects.filter(id=memory_id).delete()

    def _to_domain(self, model: NexusMemoryModel) -> Memory:
        """Mapper function: Converts a Django Model instance to a pure Domain Entity."""
        return Memory(
            id=model.id,
            user_id=model.user_id,
            type=model.memory_type,
            subject=model.subject,
            content=model.content,
            confidence=model.confidence,
            importance=model.importance,
            source=model.source,
            created_at=model.created_at,
            updated_at=model.updated_at,
            valid_from=model.valid_from,
            valid_until=model.valid_until
        )
from nexus.domain.tasks import Task, Workflow, TaskState, WorkflowState
from nexus.infrastructure.persistence.models import NexusWorkflowModel, NexusTaskModel

class DjangoTaskRepository:
    """Repository for persisting Task and Workflow states safely."""
    
    def save_workflow(self, workflow: Workflow) -> Workflow:
        model, created = NexusWorkflowModel.objects.update_or_create(
            id=workflow.id,
            defaults={
                "goal_id": workflow.goal_id,
                "state": workflow.state.value,
                "version": workflow.version
            }
        )
        # Also persist child tasks
        for task in workflow.tasks:
            self.save_task(task)
            
        return workflow
        
    def save_task(self, task: Task) -> Task:
        NexusTaskModel.objects.update_or_create(
            id=task.id,
            defaults={
                "workflow_id": task.workflow_id,
                "title": task.title,
                "state": task.state.value,
                "task_type": task.task_type,
                "assigned_agent": task.assigned_agent,
                "input_data": task.input_data,
                "output_data": task.output_data,
                "retry_count": task.retry_count
            }
        )
        return task
