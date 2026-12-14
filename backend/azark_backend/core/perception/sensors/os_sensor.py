import platform
from typing import Dict, Any
from core.perception.interfaces import BaseSensor

class OSEnvironmentSensor(BaseSensor):
    """
    A foundational sensor that allows the Nexus OS to perceive its host machine.
    Gathers basic system metrics, OS type, and architecture state.
    Later, this can be expanded with psutil for deep CPU/RAM perception.
    """
    
    def perceive(self) -> Dict[str, Any]:
        """
        Captures the current state of the underlying host operating system.
        """
        # In a production environment, we would use libraries like 'psutil' 
        # to get real-time CPU, RAM, and Disk usage here.
        system_info = {
            "os_type": platform.system(),
            "os_release": platform.release(),
            "architecture": platform.machine(),
            "python_version": platform.python_version(),
            "status": "Healthy"  # Hardcoded baseline for MVP
        }
        
        return system_info