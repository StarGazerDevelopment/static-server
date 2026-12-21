"""Zero-dependency static HTTP file server (stdlib only)."""
from .server import (  # noqa: F401
    ServerError,
    StaticHandler,
    make_server,
)

__version__ = "1.0.0"
