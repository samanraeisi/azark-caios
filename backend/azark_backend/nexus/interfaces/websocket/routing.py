from django.urls import re_path
from nexus.interfaces.websocket.consumers import NexusCycleConsumer

websocket_urlpatterns = [
    # Route matching: ws://domain/ws/nexus/cycles/<cycle_id>/
    re_path(r'^ws/nexus/cycles/(?P<cycle_id>[0-9a-f-]+)/$', NexusCycleConsumer.as_asgi()),
]