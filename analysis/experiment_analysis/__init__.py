##########################################################################
# Copyright (c) 2026 Hannes Robben                                       #
# <hannes.robben@phoenixd.uni-hannover.de>                               #
# This program is free software under the terms of the MIT license.      #
##########################################################################
"""Analysis tools for experiment files (``experiment.h5``).

``ExperimentFile`` and ``unpack_experiment`` live in :mod:`nanofactorysystem.storage` since T188 (the
GUIs and MIRA import them from there); they are re-exported here, as are the old module names
``access``, ``unpack`` and ``convert``.

- :func:`unpack_experiment`: write the whole file as PNG/CSV/TXT/JSON/ZDC files.
- :class:`ExperimentFile`: read the file at any time (also while printing) and
  store analysis results in it.
- :mod:`.ptd`: cell tables of the PTD-01 test fields and import of measured voxel sizes (T147).
- :mod:`.voxel_fit`: fit of the voxel model w(P), l(P) and the stage-B calibration file (T151).
"""

from nanofactorysystem.storage.experiment_file import ExperimentBusyError, ExperimentFile, lock_holder, resolve_file
from nanofactorysystem.storage.unpack import unpack_experiment

from . import access, convert, unpack  # noqa: F401  (old module names, aliases of the moved modules)

__all__ = ["ExperimentBusyError", "ExperimentFile", "lock_holder", "resolve_file", "unpack_experiment"]
