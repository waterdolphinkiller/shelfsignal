"""ShelfSignal pluggable site adapter exports (v0.3.0)."""

from shelfsignal.adapters.base import BaseSiteAdapter
from shelfsignal.adapters.builtins import (
    GenericSchemaAdapter,
    ShopifySiteAdapter,
    WooCommerceSiteAdapter,
)
from shelfsignal.adapters.declarative import (
    DeclarativeSiteAdapter,
    load_declarative_adapter_file,
)
from shelfsignal.adapters.registry import AdapterRegistry

__all__ = [
    "AdapterRegistry",
    "BaseSiteAdapter",
    "DeclarativeSiteAdapter",
    "GenericSchemaAdapter",
    "ShopifySiteAdapter",
    "WooCommerceSiteAdapter",
    "load_declarative_adapter_file",
]
