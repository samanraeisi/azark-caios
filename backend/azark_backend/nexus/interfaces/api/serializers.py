from rest_framework import serializers


class GoalCreateSerializer(serializers.Serializer):
    """
    Serializer for validating incoming requests to create a new Nexus Goal.
    """
    description = serializers.CharField(required=True, help_text="The main objective for the cognitive cycle.")
    priority = serializers.IntegerField(default=0)


class GoalResponseSerializer(serializers.Serializer):
    """
    Serializer for formatting the Goal creation response.
    """
    goal_id = serializers.UUIDField()
    cycle_id = serializers.UUIDField()
    state = serializers.CharField()


class TaskSerializer(serializers.Serializer):
    """
    Serializer for representing a single Task within a Workflow.
    """
    id = serializers.UUIDField()
    title = serializers.CharField()
    description = serializers.CharField()
    status = serializers.CharField()
    task_type = serializers.CharField()
    dependencies = serializers.ListField(child=serializers.UUIDField())
    assigned_agent = serializers.CharField(allow_null=True)


class WorkflowSerializer(serializers.Serializer):
    """
    Serializer for representing the complete Workflow structure to the frontend.
    """
    id = serializers.UUIDField()
    goal_id = serializers.UUIDField()
    version = serializers.IntegerField()
    nodes = TaskSerializer(many=True)