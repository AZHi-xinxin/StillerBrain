"""Compatibility imports for applications using the original gateway package."""

from importlib import import_module
import sys

from stillerbrain_gateway import __all__, __getattr__ as _gateway_attribute


def _alias(name):
    module = import_module(f"stillerbrain_gateway.{name}")
    globals()[name] = module
    sys.modules[f"{__name__}.{name}"] = module


def __getattr__(name):
    if name == "server":
        return import_module(".server", __name__)
    return _gateway_attribute(name)


# Keep the original runtime imports pointing at the same classes and shared state.
# The server entry point and optional video decoder modules load on demand.
for _name in (
    "atlas", "balance", "cache_layout", "catalog_diagnostics", "consultation_reference",
    "context_wire_evidence", "google_stream", "google_video", "google_video_response",
    "image_files", "management", "native_audio", "native_self_thought", "native_video",
    "opus_bridge", "opus_request", "opus_response", "protocol_diagnostics", "reasoning_control",
    "responses_adapter", "routes", "short_term", "short_term_wire", "tool_execution",
    "tool_image_layout", "zenmux_cache",
):
    _alias(_name)
