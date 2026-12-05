"""Plot show modes (T96): nothing by default, viewer without blocking, window only on request."""

import pytest

from nanofactorysystem.utils import figures


def test_show_mode_values():
    assert figures.show_mode(False) == "none" and figures.show_mode(None) == "none"
    assert figures.show_mode(True) == "viewer" == figures.show_mode("viewer")
    assert figures.show_mode("window") == "window"
    with pytest.raises(ValueError):
        figures.show_mode("popup")


def test_new_figure_uses_pyplot_only_for_the_window(monkeypatch):
    from matplotlib.figure import Figure

    for show in (False, True, "viewer"):
        figure, _ = figures.new_figure(show)
        assert type(figure) is Figure  # no pyplot, no Tk objects (T120)


def test_open_in_viewer_never_raises(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(figures.os, "startfile", lambda p: calls.append(p), raising=False)
    monkeypatch.setattr(figures.subprocess, "Popen", lambda args: calls.append(args))
    assert figures.open_in_viewer(tmp_path / "x.png")
    assert calls

    def broken(*a, **k):
        raise OSError("no viewer")

    monkeypatch.setattr(figures.os, "startfile", broken, raising=False)
    monkeypatch.setattr(figures.subprocess, "Popen", broken)
    assert figures.open_in_viewer(tmp_path / "x.png") is False


def test_plot_substrate_viewer_opens_a_png_without_blocking(monkeypatch):
    from nanofactorysystem import substrate_plan

    opened = []
    monkeypatch.setattr(figures, "open_in_viewer", lambda p: opened.append(p) or True)

    class Spec:
        label = "T"
        resin_edges = [(-100.0, 0.0), (100.0, 0.0), (0.0, -50.0), (0.0, 50.0)]

        def bounds(self):
            import numpy as np
            return np.array([-200.0, -200.0]), np.array([200.0, 200.0])

    substrate_plan.plot_substrate(Spec(), [], show=True)
    assert len(opened) == 1 and opened[0].suffix == ".png" and opened[0].exists()
