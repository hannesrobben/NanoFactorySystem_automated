##########################################################################
# Copyright (c) 2026 Hannes Robben                                       #
# <hannes.robben@phoenixd.uni-hannover.de>                               #
# This program is free software under the terms of the MIT license.      #
##########################################################################
"""Figures that never leave Tk objects behind for another thread (T120).

With the TkAgg backend every ``plt.subplots()`` creates a Tk window with
toolbar images and variables, even when the figure is never shown. After
``plt.close`` these Python objects stay alive until the garbage collector
frees them. If that happens in a thread other than the main thread (a camera
driver thread, for example), Tk aborts the whole process with
``Tcl_AsyncDelete: async handler deleted by the wrong thread``.

- A figure that is not shown is built without pyplot
  (:class:`matplotlib.figure.Figure`), so no Tk object is created at all.
- After a shown figure is closed, the garbage collector runs at once in the
  calling (main) thread, so the Tk objects are freed there.

Show modes (T96, maintainer decision 2026-12-05): ``False`` (default, nothing is shown),
``True`` / ``"viewer"`` (the saved PNG opens in the system image viewer, a separate process: the
run continues), ``"window"`` (the former blocking Matplotlib window).
"""
import gc
import logging
import os
import subprocess
import sys
from pathlib import Path

from matplotlib.figure import Figure


SHOW_MODES = (False, True, "viewer", "window")


def show_mode(show) -> str:
    """Normalise a show argument to ``"none"``, ``"viewer"`` or ``"window"``."""
    if show is False or show is None:
        return "none"
    if show is True or show == "viewer":
        return "viewer"
    if show == "window":
        return "window"
    raise ValueError(f"show must be one of {SHOW_MODES}, not {show!r}")


def open_in_viewer(path) -> bool:
    """Open an image file in the system viewer without waiting (never raises).

    Returns True when a viewer was started. Windows: ``os.startfile``; macOS: ``open``;
    others: ``xdg-open``.
    """
    path = Path(path)
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # noqa: S606 - opens the user's own image
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return True
    except Exception as exc:  # noqa: BLE001 - a missing viewer must not stop a print
        logging.getLogger(__name__).warning("Could not open %s in an image viewer: %s", path, exc)
        return False


def new_figure(show, **kwargs):
    """ Return ``(figure, axes)``: a pyplot figure if it will be shown, else a plain Figure.

    Parameters
    ----------
    show : bool
        The figure will be shown with :func:`finish_figure`.
    **kwargs
        Passed to ``plt.subplots`` / ``Figure`` (e.g. ``figsize``).

    Returns
    -------
    (matplotlib.figure.Figure, matplotlib.axes.Axes)
    """

    if show_mode(show) == "window":
        import matplotlib.pyplot as plt
        return plt.subplots(**kwargs)
    figure = Figure(**kwargs)
    return figure, figure.add_subplot()


def finish_figure(figure, show: bool) -> None:
    """ Show a figure from :func:`new_figure` (blocking) and free its Tk objects in this thread.

    Parameters
    ----------
    figure : matplotlib.figure.Figure
    show : bool
        Same value as for :func:`new_figure`.
    """

    if show_mode(show) == "window":
        import matplotlib.pyplot as plt
        plt.show()
        plt.close(figure)
        gc.collect()
