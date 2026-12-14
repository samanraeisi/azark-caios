import logging
from typing import Dict
from datetime import datetime, timezone

from core.world_model.state import WorldState, ResourceState
from core.perception.interfaces import BaseSensor, PerceptionEngineProtocol

class PerceptionEngine(PerceptionEngineProtocol):
    """
    The concrete implementation of the Perception Engine.
    Acts as the sensory nervous system for the Nexus OS. It polls all registered 
    sensors and aggregates their raw data into a unified, coherent World Model.
    """
    
    def __init__(self):
        self.sensors: Dict[str, BaseSensor] = {}
        self.logger = logging.getLogger("PerceptionEngine")

    def register_sensor(self, sensor_name: str, sensor: BaseSensor) -> None:
        """
        Registers a new sensory capability to the engine (e.g., 'Vision', 'OS_Monitor').
        """
        self.sensors[sensor_name] = sensor
        self.logger.info(f"[PERCEPTION] Registered new sensor: {sensor_name}")

    def observe_environment(self, current_world_model: WorldState) -> WorldState:
        """
        Executes the 'Perceive' phase of the cognitive loop.
        Iterates over all sensors, extracts data, and mutates the current World Model.
        """
        self.logger.debug("[PERCEPTION] Sweeping environment across all sensors...")
        
        for name, sensor in self.sensors.items():
            try:
                # 1. Fetch raw sensory data
                raw_data = sensor.perceive()
                
                # 2. Translate raw data into a structured ResourceState for the World Model
                resource_state = ResourceState(
                    resource_id=f"sensor_{name}",
                    status=raw_data.get("status", "Unknown"),
                    metadata=raw_data,
                    last_updated=datetime.now(timezone.utc)
                )
                
                # 3. Update the World Model
                current_world_model.update_resource(resource_state)
                
            except Exception as e:
                self.logger.error(f"[PERCEPTION ERROR] Sensor '{name}' failed during observation: {e}")
                
        # Update the global timestamp of the World Model to 'NOW'
        current_world_model.timestamp = datetime.now(timezone.utc)
        return current_world_model