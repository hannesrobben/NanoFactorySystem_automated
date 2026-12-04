"""DHM measurement recipes (T85): defaults, overrides, unknown keys, contract form."""
import pytest

from nanofactorysystem.measurement import DhmRecipe, RecipeSet, legacy_n_frames


def test_defaults_are_the_legacy_mode():
    recipe = DhmRecipe()
    assert recipe.mode == "legacy_raw" and recipe.n_frames is None
    assert [recipe.effective_n_frames("grid", p) for p in ("before", "layer", "after")] == [10, 10, 20]
    assert [recipe.effective_n_frames("marker", p) for p in ("before", "layer", "after")] == [1, 1, 11]
    assert legacy_n_frames("grid", "after") == 20
    assert recipe.keep_raw == "all" and recipe.background["policy"] == "per_structure"
    assert recipe.ignored_in_legacy() == []


def test_unknown_keys_are_kept_and_sent():
    recipe = DhmRecipe.from_dict({"mode": "products", "n_frames": 5, "wait_for_evaluation": True,
                                  "new_mode": {"a": 1}})
    assert recipe.extra == {"wait_for_evaluation": True, "new_mode": {"a": 1}}
    assert DhmRecipe.from_dict(recipe.to_dict()) == recipe
    message = recipe.to_message(recipe.effective_n_frames("grid", "layer"))
    assert message["new_mode"] == {"a": 1} and message["n_frames"] == 5
    assert message["outputs"] == ["phase", "intensity_rel"]
    assert message["exposure"] == {"policy": "calibrated", "exposure_us": None}
    assert DhmRecipe(products=["phase", "field"], post={"level": {"order": 1}}).to_message(1)["postprocess"] == [
        {"name": "level", "params": {"order": 1}}]


def test_invalid_values_are_refused():
    with pytest.raises(ValueError, match="mode"):
        DhmRecipe(mode="live")
    with pytest.raises(ValueError, match="n_frames"):
        DhmRecipe(n_frames=0)
    with pytest.raises(ValueError, match="products"):
        DhmRecipe(products=["height"])
    with pytest.raises(ValueError, match="phase"):
        RecipeSet(phases={"during": {}})


def test_overrides_per_phase_and_structure():
    recipes = RecipeSet(default=DhmRecipe(mode="products", n_frames=10),
                        phases={"after": {"n_frames": 30}},
                        structures={"lens": {"products": ["phase", "intensity", "field"]}},
                        structure_phases={"lens": {"layer": {"n_frames": 3, "mode": "off"}}})
    assert recipes.resolve(None, "after").n_frames == 30
    assert recipes.resolve("rect", "layer").n_frames == 10
    lens_layer = recipes.resolve("lens", "layer")
    assert lens_layer.n_frames == 3 and lens_layer.mode == "off" and "field" in lens_layer.products
    assert recipes.resolve("lens", "after").n_frames == 30
    assert RecipeSet.from_dict(recipes.to_dict()) == recipes


def test_legacy_mode_lists_ignored_fields():
    recipe = DhmRecipe(n_frames=4, keep_raw="none", unwrap="none")
    assert recipe.ignored_in_legacy() == ["keep_raw", "unwrap"]


@pytest.mark.slow
def test_recipes_in_a_dry_run(test_config, dummy_backend, no_sleep, tmp_path, dhm_registry, dhm_service_args):
    """ A spec with recipes: the set is stored, `off` skips captures, `n_frames` replaces the count. """
    import matplotlib
    matplotlib.use("Agg")
    from nanofactorysystem.aerobasic.programs.drawings.lines import Rectangle3D
    from nanofactorysystem.devices.coordinate_system import Point2D, Point3D
    from nanofactorysystem.experiment_spec import ExperimentSpec, StructureSpec, run_experiment
    from nanofactorysystem.storage import ExperimentStore

    recipes = RecipeSet(default=DhmRecipe(mode="products", n_frames=2), phases={"layer": {"mode": "off"}},
                        structures={"rect": {"wait_for_evaluation": False}})
    spec = ExperimentSpec(
        name="recipe_test", objective="Zeiss 20x", center=Point2D(1310, 19500), grid=(1, 1), skip_corner=True,
        sys_args=dhm_service_args(fakeShape=[4, 4]), dhm_recipes=recipes.to_dict(), materials={"resin": "ResinDHM"},
        structures=[StructureSpec("rect", Rectangle3D(Point3D(0, 0, -1), 20, 20, 2, hatch_size=2.0,
                                                      slice_size=1.0, velocity=1000, acceleration=500))])
    assert ExperimentSpec.from_json(spec.to_json()).dhm_recipes == recipes.to_dict()
    folder = run_experiment(spec, user="Test", resin_edges=[[5720, 22330], [-3333, 22420], [1660, 17212],
                                                            [1200, 27190]],
                            path=tmp_path / "out", backend=dummy_backend, plane=dummy_backend.world.sample.plane(),
                            material_registry=dhm_registry)
    store = ExperimentStore.open(folder)
    assert RecipeSet.from_dict(store.read_dhm_recipes()) == recipes
    captures = [c for c in store.read().captures if c.kind == "dhm"]
    assert {c.phase for c in captures} == {"before", "after"}  # layer captures are off
    for capture in captures:
        job = store.read_capture_job(capture.capture_id)
        assert capture.image_count == 2 and job["recipe"]["n_frames"] == 2
        assert job["recipe"]["message_type"] == "MeasurementRecipe" and job["recipe"]["wait_for_evaluation"] is False


def test_stability_product_needs_recipe_1_1():
    """T211: the product ``stability`` maps to the output of MeasurementRecipe 1.1 (DHMConnect DL-A3c)."""
    plain = DhmRecipe(mode="products").to_message(3)
    assert plain["schema_version"] == "1.0" and "stability" not in plain["outputs"]
    message = DhmRecipe(mode="products", products=["phase", "intensity", "stability"]).to_message(3)
    assert message["schema_version"] == "1.1"
    assert message["outputs"] == ["phase", "intensity_rel", "stability"]
    recipe = DhmRecipe.from_dict({"mode": "products", "products": ["stability"]})
    assert DhmRecipe.from_dict(recipe.to_dict()) == recipe
    with pytest.raises(ValueError, match="stability"):
        DhmRecipe(products=["coherence"])


def test_stability_reaches_the_service_message_and_the_stored_product(tmp_path):
    from nanofactorysystem.backends.dummy.dhm_service import FakeDhmServiceClient

    client = FakeDhmServiceClient(shape=(4, 4))
    context = client.open_context("exp-t211")["context_id"]
    message = DhmRecipe(mode="products", products=["phase", "stability"]).to_message(2)
    job = client.measure(context, {"capture_id": "c1"}, message)
    header, buffers = client.result(job.job_id)
    assert buffers["stability"].dtype == "float32" and buffers["stability"].shape == (4, 4)
    names = [b["name"] for b in header["product_set"]["reconstruction"]["buffers"]]
    assert "stability" in names
