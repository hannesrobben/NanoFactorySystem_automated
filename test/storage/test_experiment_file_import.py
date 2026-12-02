"""Import paths of ExperimentFile and unpack_experiment (T188)."""

import importlib


def test_storage_exports_experiment_file_and_unpacker():
    from nanofactorysystem import storage
    from nanofactorysystem.storage.experiment_file import ExperimentFile
    from nanofactorysystem.storage.unpack import unpack_experiment

    assert storage.ExperimentFile is ExperimentFile
    assert storage.unpack_experiment is unpack_experiment
    for name in ("ExperimentBusyError", "lock_holder", "resolve_file"):
        assert hasattr(storage, name)


def test_old_analysis_names_are_the_moved_modules():
    """ ``experiment_analysis`` (analysis/, on the pytest pythonpath) keeps working and points to the package. """

    import experiment_analysis
    from nanofactorysystem.storage import convert, experiment_file, unpack

    assert experiment_analysis.ExperimentFile is experiment_file.ExperimentFile
    assert experiment_analysis.unpack_experiment is unpack.unpack_experiment
    assert importlib.import_module("experiment_analysis.access") is experiment_file
    assert importlib.import_module("experiment_analysis.unpack") is unpack
    assert importlib.import_module("experiment_analysis.convert") is convert
