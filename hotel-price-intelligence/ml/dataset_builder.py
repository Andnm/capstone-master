# Legacy import bridge that loads the shared dataset builder package
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys

_directory = Path(__file__).resolve().parent / "shared" / "dataset_builder"
_spec = spec_from_file_location(__name__, _directory / "__init__.py", submodule_search_locations=[str(_directory)])
if _spec is None or _spec.loader is None:
    raise ImportError(f"missing shared dataset builder: {_directory}")
_package = module_from_spec(_spec)
sys.modules[__name__] = _package
_spec.loader.exec_module(_package)
