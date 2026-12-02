##########################################################################
# Copyright (c) 2026 Hannes Robben                                       #
# <hannes.robben@phoenixd.uni-hannover.de>                               #
# This program is free software under the terms of the MIT license.      #
##########################################################################
"""Moved to :mod:`nanofactorysystem.storage.experiment_file` (T188); kept so that old imports keep working.

The name ``experiment_analysis.access`` is the same module object as the new one, so attributes and
patches reach the code that runs.
"""

import sys

from nanofactorysystem.storage import experiment_file as _module

sys.modules[__name__] = _module
