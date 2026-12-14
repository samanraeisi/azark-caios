from django.urls import path
from nexus.interfaces.api.views import (
    OfflineStatusAPIView,
    KnowledgeQueryAPIView,
    GoalAPIView, 
    WorkflowAPIView, 
    PendingPermissionsAPIView, 
    PermissionDecisionAPIView,
    NetworkStatusAPIView
)

urlpatterns = [
    # POST /api/nexus/goals/
    path('goals/', GoalAPIView.as_view(), name='nexus-goals'),

    # GET /api/nexus/cycles/<uuid:cycle_id>/graph/
    path('cycles/<uuid:cycle_id>/graph/', WorkflowAPIView.as_view(), name='nexus-cycle-graph'),

    # Security Permission Bridge Endpoints (AG-04 / AG-05)
    path('security/permissions/pending/', PendingPermissionsAPIView.as_view(), name='pending-permissions'),
    path('security/permissions/<str:request_id>/<str:action>/', PermissionDecisionAPIView.as_view(), name='permission-decision'),
    path('system/offline-status/', OfflineStatusAPIView.as_view(), name='offline-status'),
    path('knowledge/query/', KnowledgeQueryAPIView.as_view(), name='knowledge-query'),
    path('security/network/status/', NetworkStatusAPIView.as_view(), name='network-status'),
    path('security/network/override/', NetworkStatusAPIView.as_view(), name='network-override'),
]