class AzarkEventBusError(Exception):
    """Base exception class for all AZARK OS event bus related errors."""
    pass


class BrokerConnectionError(AzarkEventBusError):
    """Raised when the connection to the Redis broker fails or is unexpectedly lost."""
    pass


class EventRoutingError(AzarkEventBusError):
    """Raised when an event cannot be properly parsed or routed to its designated handlers."""
    pass