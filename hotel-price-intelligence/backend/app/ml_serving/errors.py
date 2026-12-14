# Exception hierarchy for the model-serving layer
from __future__ import annotations


class ServingError(Exception):
    code = "serving_error"


class RegistryError(ServingError):
    code = "registry_error"


class IntegrityError(ServingError):
    code = "integrity_error"


class RuntimeMismatchError(ServingError):
    code = "runtime_mismatch"


class IdentityError(ServingError):
    code = "bundle_identity"


class InputContractError(ServingError):
    code = "input_contract"


class ReplayError(ServingError):
    code = "replay"


class SnapshotError(ServingError):
    code = "snapshot"
