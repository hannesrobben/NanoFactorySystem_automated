"""System GUI (``nanofactorysystem.gui``, F15; design ``docs/design/SYSTEM_GUI.md``).

Optional: extra ``[gui]`` (PySide6, pyqtgraph) plus the shared blocks ``nfqt`` (repository
``Code/nfqt``). ``import nanofactorysystem`` never imports this package or Qt; ``offaxisholo.gui`` and
``mira.gui`` are imported only optionally (T199). Start with ``nanofactory-gui`` or
``python -m nanofactorysystem.gui``.
"""

__all__ = ["main"]


def main(argv=None) -> int:
    """Start the GUI (imports Qt only when called)."""
    from .app import main as _main

    return _main(argv)
