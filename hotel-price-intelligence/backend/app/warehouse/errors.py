# Fail-closed error classes for the warehouse build
from __future__ import annotations


class WarehouseError(Exception):
    pass


class ManifestError(WarehouseError):
    pass


class OwnershipConflictError(ManifestError):
    pass


class NamingError(WarehouseError):
    pass


class SqlScriptError(WarehouseError):
    pass


class SchemaMismatchError(WarehouseError):
    pass


class PreflightError(WarehouseError):
    pass


class CoreImportError(WarehouseError):
    pass


class CanonicalizationError(WarehouseError):
    pass


class ValidationError(WarehouseError):
    pass


class BatchStateError(WarehouseError):
    pass


class ProvenanceError(WarehouseError):
    pass
