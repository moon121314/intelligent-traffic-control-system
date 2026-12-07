from django.urls import path

from interlock import views

urlpatterns = [
    path("api/junctions", views.junctions),
    path("api/junctions/<int:junction_id>", views.junction_detail),
    path("api/junctions/<int:junction_id>/commands", views.junction_commands),
    path("api/junctions/<int:junction_id>/history", views.junction_history),
    path("api/junctions/<int:junction_id>/recovery", views.junction_recovery),
    path("api/junctions/<int:junction_id>/controller/status", views.controller_status),
    path("api/controller/ack", views.controller_ack),
    path("api/telemetry/events", views.telemetry_events),
]
