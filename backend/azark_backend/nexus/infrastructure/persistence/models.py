import uuid
from django.db import models


class NexusGoalModel(models.Model):
    """
    Django ORM persistence model for the Nexus Goal entity.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user_id = models.UUIDField(db_index=True)
    description = models.TextField()
    status = models.CharField(max_length=50)
    priority = models.IntegerField(default=0)
    metadata = models.JSONField(default=dict)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "nexus_goals"


class NexusMemoryModel(models.Model):
    """
    Django ORM persistence model for the Nexus Memory entity.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user_id = models.UUIDField(db_index=True)
    memory_type = models.CharField(max_length=50)
    subject = models.CharField(max_length=255)
    content = models.JSONField()
    
    confidence = models.FloatField(default=1.0)
    importance = models.FloatField(default=0.0)
    source = models.CharField(max_length=100)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "nexus_memories"

class NexusWorkflowModel(models.Model):
    """ORM Model for tracking Workflow states (Restart-safety)."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    goal_id = models.UUIDField(db_index=True)
    state = models.CharField(max_length=50, default="PENDING")
    version = models.IntegerField(default=1)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "nexus_workflows"

class NexusTaskModel(models.Model):
    """ORM Model for persisting individual Tasks and their execution state."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workflow_id = models.UUIDField(db_index=True)
    title = models.CharField(max_length=255)
    state = models.CharField(max_length=50, default="PENDING")
    task_type = models.CharField(max_length=100)
    assigned_agent = models.CharField(max_length=100, null=True, blank=True)
    
    input_data = models.JSONField(default=dict)
    output_data = models.JSONField(default=dict)
    retry_count = models.IntegerField(default=0)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "nexus_tasks"
