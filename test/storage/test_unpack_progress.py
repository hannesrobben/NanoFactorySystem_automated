"""Progress and cancel of the experiment unpacker (T187)."""
import pytest

from dhm_example import write_dhm_example
from nanofactorysystem.progress import CancelToken, OperationCancelled
from nanofactorysystem.storage import unpack_experiment


def test_unpack_reports_progress(tmp_path):
    path = write_dhm_example(tmp_path / "exp")
    calls = []
    target = unpack_experiment(path.parent, tmp_path / "out", previews=False,
                               progress=lambda f, m: calls.append((f, m)))
    fractions = [f for f, _ in calls]
    assert fractions == sorted(fractions) and fractions[-1] == 1.0
    assert any(m == "writing datasets" for _, m in calls)
    assert (target / "README.txt").exists()


@pytest.mark.parametrize("existed", [False, True])
def test_cancelled_unpack_leaves_no_output(tmp_path, existed):
    path = write_dhm_example(tmp_path / "exp")
    target = tmp_path / "out"
    if existed:
        target.mkdir()
    token = CancelToken()
    calls = []

    def progress(fraction, message):
        calls.append(fraction)
        if len(calls) == 4:
            token.cancel()

    with pytest.raises(OperationCancelled):
        unpack_experiment(path.parent, target, previews=False, progress=progress, cancel=token)
    assert target.exists() == existed
    if existed:
        assert list(target.iterdir()) == []
