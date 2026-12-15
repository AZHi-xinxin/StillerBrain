"""StillerBrain gateway public API."""

from importlib import import_module

__all__ = ["GatewayApplication", "GatewayConfig", "GatewayError"]


def __getattr__(name):
    # Keep the package import lightweight for python -m stillerbrain_gateway.server.
    if name in __all__:
        return getattr(import_module(".server", __name__), name)
    raise AttributeError(name)
