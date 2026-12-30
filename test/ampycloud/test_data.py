"""
Copyright (c) 2021-2026 MeteoSwiss, contributors listed in AUTHORS.

Distributed under the terms of the 3-Clause BSD License.

SPDX-License-Identifier: BSD-3-Clause

Module content: tests for the data module
"""

# Import from Python
import warnings
import numpy as np
import pandas as pd
from pytest import raises, warns, mark, param
import pytest

# Import from the module to test
from ampycloud.errors import AmpycloudError, AmpycloudWarning
from ampycloud.ceilo_data import CeiloChunk
from ampycloud.utils import mocker
from ampycloud import dynamic, reset_prms, hardcoded


def test_ceilochunk_init():
    """Test the init method of the CeiloChunk class."""

    n_ceilos = 4
    lookback_time = 1200
    rate = 30

    # Create some fake data to get started
    # 1 very flat layer with no gaps
    mock_data = mocker.mock_layers(
        n_ceilos,
        lookback_time,
        rate,
        [{"height": 1000, "height_std": 10, "sky_cov_frac": 1, "period": 100, "amplitude": 0}],
    )
    # The following line is required as long as the mocker module issues mock data with type 99.
    mock_data.iloc[-1, mock_data.columns.get_loc("type")] = 1

    # Instantiate a CeiloChunk entity ...
    chunk = CeiloChunk(mock_data)
    # Simple check of the number of ceilometers
    assert len(chunk.data) == len(mock_data)

    # Now initialize a CeiloChunk with the same data, but with the MSA set to 0 ft
    dynamic.AMPYCLOUD_PRMS["MSA"] = 0
    dynamic.AMPYCLOUD_PRMS["MSA_HIT_BUFFER"] = 0
    chunk = CeiloChunk(mock_data)
    # Applying the MSA should crop any Type 2 or more hits, and change Type 1 or less to Type 0.
    assert len(chunk.data) == len(mock_data[mock_data.type <= 1])
    assert not np.any(chunk.data.type > 0)
    # Verify the class MSA value is correct too ...
    assert chunk.msa == 0

    # And now again, but this time with a large hit buffer that coverts all the data
    dynamic.AMPYCLOUD_PRMS["MSA"] = 0
    dynamic.AMPYCLOUD_PRMS["MSA_HIT_BUFFER"] = mock_data["height"].max() + 10
    chunk = CeiloChunk(mock_data)
    assert len(chunk.data) == len(mock_data)

    # Check that feeding an empty dataframe crashes properly
    with raises(AmpycloudError):
        _ = CeiloChunk(mock_data[:0])

    # Check the ability to manually specifiy parameters at init without messing up the default ones
    chunk = CeiloChunk(mock_data, prms={"MSA": -30})
    assert chunk.msa == -30
    assert dynamic.AMPYCLOUD_PRMS["MSA"] == 0

    # Check the ability to set nested parameters in one go
    chunk = CeiloChunk(mock_data, prms={"GROUPING_PRMS": {"height_pad_perc": "test"}})
    assert chunk.prms["GROUPING_PRMS"]["height_pad_perc"] == "test"
    assert dynamic.AMPYCLOUD_PRMS["GROUPING_PRMS"]["height_pad_perc"] == +10

    # Check that warnings are raised in case bad parameters are given
    with warns(AmpycloudWarning):
        chunk = CeiloChunk(mock_data, prms={"SMTH_BAD": 0})
        assert chunk.prms == dynamic.AMPYCLOUD_PRMS

    # Let's not forget to reset the dynamic parameters to not mess up the other tests
    reset_prms()


@mark.parametrize(
    "height,expected_flag",
    [
        param(1000, False, id="low clouds"),
        param(15000, True, id="high clouds"),
    ],
)
def test_clouds_above_msa_buffer_flag(height: int, expected_flag: bool):
    """Test the high clouds flagging routine."""

    dynamic.AMPYCLOUD_PRMS["MAX_HITS_OKTA0"] = 3
    dynamic.AMPYCLOUD_PRMS["MSA"] = 10000
    dynamic.AMPYCLOUD_PRMS["MSA_HIT_BUFFER"] = 1000

    n_ceilos = 4
    lookback_time = 1200
    rate = 30
    # Create some fake data to get started
    # 1 very flat layer with no gaps
    mock_data = mocker.mock_layers(
        n_ceilos,
        lookback_time,
        rate,
        [{"height": height, "height_std": 10, "sky_cov_frac": 0.1, "period": 100, "amplitude": 0}],
    )
    chunk = CeiloChunk(mock_data)
    assert chunk.clouds_above_msa_buffer == expected_flag

    reset_prms()


def test_ceilochunk_basic():
    """Test the basic methods of the CeiloChunk class."""

    n_ceilos = 4
    lookback_time = 1200
    rate = 30

    # Create some fake data to get started
    # 1 very flat layer with no gaps
    mock_data = mocker.mock_layers(
        n_ceilos,
        lookback_time,
        rate,
        [{"height": 1000, "height_std": 10, "sky_cov_frac": 1, "period": 100, "amplitude": 0}],
    )

    # Instantiate a CeiloChunk entity ...
    chunk = CeiloChunk(mock_data)

    # Simple check of the number of ceilometers
    assert len(chunk.ceilos) == n_ceilos
    # Check that I have the correct number of hits per layer
    assert chunk.max_hits_per_layer == np.ceil(lookback_time / rate) * n_ceilos
    # Correct data length
    assert len(chunk.data) == n_ceilos * lookback_time / rate
    # Correct ceilo names
    assert all(item in ["0", "1", "2", "3"] for item in chunk.ceilos)
    # No sli/gro/lay without doing anything
    assert all(item is None for item in [chunk.slices, chunk.groups, chunk.layers])
    # Assess the METAR generation when no processing was done
    with raises(AmpycloudError):
        assert chunk.metar_msg()
    # Idem for the individual sli/gro/lay
    with raises(AmpycloudError):
        assert chunk.metarize("slices")
    # Check that the order is respected
    with raises(AmpycloudError):
        assert chunk.find_groups()
    with raises(AmpycloudError):
        assert chunk.find_layers()

    # Run the slicing step
    chunk.find_slices()
    assert chunk.n_slices == 1

    # Run the grouping step
    chunk.find_groups()
    assert chunk.n_groups == 1

    # Run the layering step
    chunk.find_layers()
    assert chunk.n_layers == 1

    # Make sure that re-generating groups after layers were found raises an issue.
    with raises(AmpycloudError):
        assert chunk.find_groups()

    # Assert the METAR-like message
    assert chunk.metar_msg() == "OVC009"
    assert chunk.metar_msg(which="groups") == "OVC009"


@mark.parametrize(
    "height1,height2,height3,ngroups_expected",
    [
        param(250.0, 800.0, 1200.0, 3, id="gt min sep"),
        param(250.0, 500.0, 1200.0, 3, id="eq min sep"),
        param(250.0, 350.0, 1200.0, 2, id="gt min sep"),
        param(250.0, 350.0, 500.0, 2, id="multiple overlaps no second merge"),
        param(250.0, 350.0, 400.0, 1, id="multiple overlaps with second merge"),
    ],
)
def test_group_separation(height1: float, height2: float, height3: float, ngroups_expected: int):
    """Test if the separation of close groups works as intended."""

    # create some fake data:
    fake_hits = [height1] * 50 + [height2] * 50 + [height3] * 50
    fake_data = pd.DataFrame(
        {
            "ceilo": ["Ceilometer.PO"] * 150,
            "dt": [t for t in range(-1500, 0, 10)],
            "height": fake_hits,
            "type": [1] * 150,
        }
    )
    fake_grp_ids = [1] * 50 + [2] * 50 + [3] * 50
    fake_data["ceilo"] = fake_data["ceilo"].astype(pd.StringDtype())
    fake_data["dt"] = fake_data["dt"].astype(np.float64)
    ceilo_chunk = CeiloChunk(fake_data, prms={"MIN_SEP_VALS": [250, 1000], "MIN_SEP_LIMS": [10000]})
    ceilo_chunk.data["group_id"] = fake_grp_ids
    ceilo_chunk._merge_close_groups()

    assert len(ceilo_chunk.data["group_id"].unique()) == ngroups_expected

    reset_prms()


def test_bad_layer_sep_lims():
    """Test that giving problematic layer separation limits does raise an error."""

    # Make sure that bad layering min sep values raises an error
    dynamic.AMPYCLOUD_PRMS["MIN_SEP_VALS"] = [150, 1000]
    dynamic.AMPYCLOUD_PRMS["MIN_SEP_LIMS"] = [5000, 10000]

    n_ceilos = 4
    lookback_time = 1200
    rate = 30

    # Create some fake data to get started
    # 1 very flat layer with no gaps
    mock_data = mocker.mock_layers(
        n_ceilos,
        lookback_time,
        rate,
        [{"height": 1000, "height_std": 10, "sky_cov_frac": 1, "period": 100, "amplitude": 0}],
    )

    # Instantiate a CeiloChunk entity ...
    chunk = CeiloChunk(mock_data)

    # Do the dance ...
    chunk.find_slices()

    with raises(AmpycloudError):
        chunk.find_groups()
        chunk.find_layers()

    reset_prms()


def test_ceilochunk_nocld():
    """Test the methods of CeiloChunks when no clouds are seen in the interval."""

    n_ceilos = 4
    lookback_time = 1200
    rate = 30

    # Create some fake data to get started
    # 1 very flat layer with no gaps
    mock_data = mocker.mock_layers(
        n_ceilos,
        lookback_time,
        rate,
        [{"height": 1000, "height_std": 10, "sky_cov_frac": 0, "period": 100, "amplitude": 0}],
    )

    # Instantiate a CeiloChunk entity ...
    chunk = CeiloChunk(mock_data)

    # Do the dance ...
    chunk.find_slices()
    chunk.find_groups()
    chunk.find_layers()

    # Assert the final METAR code is correct
    assert chunk.metar_msg() == "NCD"


@mark.parametrize(
    "height",
    [
        param(10500, id="in buffer"),
        param(15000, id="above buffer"),
    ],
)
def test_ceilochunk_highcld(height):
    """Test the methods of CeiloChunks when high clouds are seen in the interval."""

    dynamic.AMPYCLOUD_PRMS["MAX_HITS_OKTA0"] = 3
    dynamic.AMPYCLOUD_PRMS["MSA"] = 10000
    dynamic.AMPYCLOUD_PRMS["MSA_HIT_BUFFER"] = 1000

    n_ceilos = 4
    lookback_time = 1200
    rate = 30
    # Create some fake data to get started
    # 1 very flat layer with no gaps
    mock_data = mocker.mock_layers(
        n_ceilos,
        lookback_time,
        rate,
        [{"height": height, "height_std": 10, "sky_cov_frac": 0.1, "period": 100, "amplitude": 0}],
    )

    # Instantiate a CeiloChunk entity ...
    chunk = CeiloChunk(mock_data)

    # Do the dance ...
    chunk.find_slices()
    chunk.find_groups()
    chunk.find_layers()

    # Assert the final METAR code is correct
    assert chunk.metar_msg() == "NSC"

    reset_prms()


def test_ceilochunk_2lay():
    """Test the methods of CeiloChunks when 2 layers are seen in the interval."""

    n_ceilos = 4
    lookback_time = 1200
    rate = 30

    # Create some fake data to get started
    mock_data = mocker.mock_layers(
        n_ceilos,
        lookback_time,
        rate,
        [
            {"height": 1000, "height_std": 10, "sky_cov_frac": 0.5, "period": 100, "amplitude": 0},
            {"height": 2000, "height_std": 10, "sky_cov_frac": 0.5, "period": 100, "amplitude": 0},
        ],
    )

    # Instantiate a CeiloChunk entity ...
    chunk = CeiloChunk(mock_data)

    # Do the dance ...
    chunk.find_slices()
    chunk.find_groups()
    chunk.find_layers()

    # Assert the final METAR code is correct
    assert chunk.metar_msg() == "SCT009 SCT019"


def test_layering_singlepts():
    """Test the layering step when there is a single time steps. See #62 for the motivation."""

    mock_data = pd.DataFrame(
        np.array([["dummy", -1, 2300, 1], ["dummy", -1, 4000, 2], ["dummy", -1, 4500, 3]]),
        columns=["ceilo", "dt", "height", "type"],
    )

    # Set the proper column types
    for col, tpe in hardcoded.REQ_DATA_COLS.items():
        mock_data[col] = mock_data.loc[:, col].astype(tpe)

    # Instantiate a CeiloChunk entity ...
    chunk = CeiloChunk(mock_data)

    # Do the dance ...
    chunk.find_slices()
    chunk.find_groups()
    chunk.find_layers()

    # Check that the GMM was never executed
    assert np.all(chunk.groups.loc[:, "ncomp"] == -1)
    # Check that the resulting layers and groups are the same
    assert np.all(chunk.groups.loc[:, "code"] == chunk.layers.loc[:, "code"])


def test_layering_singleval():
    """Test the layering step when there is a single height value. See #76 for details."""

    data = np.array([np.ones(30), np.arange(0, 30, 1), np.ones(30) * 170000, np.ones(30)])

    mock_data = pd.DataFrame(data.T, columns=["ceilo", "dt", "height", "type"])

    # Set the proper column types
    for col, tpe in hardcoded.REQ_DATA_COLS.items():
        mock_data[col] = mock_data.loc[:, col].astype(tpe)

    # Instantiate a CeiloChunk entity ...
    chunk = CeiloChunk(mock_data)

    # Do the dance ...
    chunk.find_slices()
    chunk.find_groups()
    chunk.find_layers()

    # Check that the GMM was never executed
    assert np.all(chunk.groups.loc[:, "ncomp"] == -1)


def test_coplanar_hull():
    """Test that the complex hull calculation does not crash the code if points are co-planar."""

    data = np.array([np.ones(10), np.arange(0, 10, 1), np.arange(0, 10, 1), np.ones(10)])

    mock_data = pd.DataFrame(data.T, columns=["ceilo", "dt", "height", "type"])

    # Set the proper column types
    for col, tpe in hardcoded.REQ_DATA_COLS.items():
        mock_data[col] = mock_data.loc[:, col].astype(tpe)

    # Instantiate a CeiloChunk entity ...
    chunk = CeiloChunk(mock_data)

    # Do the dance ...
    chunk.find_slices()

    # Points are coplanar, the fluffiness should be forced to 0
    assert chunk.slices.loc[0, "fluffiness"] == 0


def test_layering_dualeval():
    """Test the layering step when there are two single height values. See #78 for details."""

    data1 = np.array([np.ones(30), np.arange(0, 30, 1), np.ones(30) * 120, np.ones(30) * 1])
    data2 = np.array([np.ones(30), np.arange(0, 30, 1), np.ones(30) * 150, np.ones(30) * 2])

    mock_data = pd.DataFrame(np.concatenate([data1, data2], axis=1).T, columns=["ceilo", "dt", "height", "type"])

    # Set the proper column types
    for col, tpe in hardcoded.REQ_DATA_COLS.items():
        mock_data[col] = mock_data.loc[:, col].astype(tpe)

    # Instantiate a CeiloChunk entity ...
    chunk = CeiloChunk(mock_data)

    # Do the dance ...
    chunk.find_slices()
    chunk.find_groups()
    # The layering should be solid enough to not complain if there are only two values in the data
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warnings.simplefilter("default", category=FutureWarning)  # Fixes #87
        chunk.find_layers()


def _mock_layer_from_two_ceilos_with_narrow_stds_and_close_hits(n1: int, n2: int):
    dts1 = np.linspace(-900.0, 0.0, n1)
    layer_ceilo1 = mocker.flat_layer(dts1, 310.0, 2.0, 1.0)
    layer_ceilo1["ceilo"] = np.array(["ceilo1"] * len(layer_ceilo1), dtype=str)
    dts2 = np.linspace(-908.0, -8.0, n2)
    layer_ceilo2 = mocker.flat_layer(dts2, 460.0, 2.0, 1.0)
    layer_ceilo2["ceilo"] = np.array(["ceilo2"] * len(layer_ceilo2), dtype=str)
    combined_layer = pd.concat([layer_ceilo1, layer_ceilo2])
    combined_layer["type"] = np.ones_like(combined_layer["height"], dtype=int)

    return combined_layer.sort_values("dt")


def test_localized_base_height_calculation():
    """Test the localized base height calculation."""

    dynamic.AMPYCLOUD_PRMS["BASE_LVL_HEIGHT_PERC"] = 50
    dynamic.AMPYCLOUD_PRMS["MSA"] = 10000
    dynamic.AMPYCLOUD_PRMS["MIN_SEP_VALS"] = [250, 1000]  # make sure there is only 1 layer.

    mock_layer = _mock_layer_from_two_ceilos_with_narrow_stds_and_close_hits(100, 200)
    chunk_filtered = CeiloChunk(mock_layer, prms={"EXCLUDE_FOR_BASE_HEIGHT_CALC": "ceilo2"})
    chunk_filtered.find_slices()
    chunk_filtered.find_groups()
    chunk_filtered.find_layers()

    # Since the SD of the two layers is 2ft, it's highly unlikely that the following condition
    # 1) is not met if the filtering works (310+/-2 ft)
    # 2) is met if the filtering doesn't (in total twice as many point at 460 +/-2 ft)
    assert chunk_filtered.layers.loc[0, "height_base"] < 330.0


def test_localized_base_hgt_calc_fallback():
    """Test if the localized base height calculation falls back if there are too
    few hits after filtering by ceilo."""

    dynamic.AMPYCLOUD_PRMS["MAX_HITS_OKTA0"] = 3
    dynamic.AMPYCLOUD_PRMS["BASE_LVL_HEIGHT_PERC"] = 1
    dynamic.AMPYCLOUD_PRMS["MSA"] = 10000
    dynamic.AMPYCLOUD_PRMS["MIN_SEP_VALS"] = [250, 1000]  # make sure there is only 1 layer.

    mock_layer = _mock_layer_from_two_ceilos_with_narrow_stds_and_close_hits(2, 200)
    chunk_filtered = CeiloChunk(mock_layer, prms={"EXCLUDE_FOR_BASE_HEIGHT_CALC": "ceilo2"})
    chunk_filtered.find_slices()
    chunk_filtered.find_groups()
    with pytest.warns(AmpycloudWarning, match="will fall back to use all data"):
        chunk_filtered.find_layers()
    reset_prms()


def test_downsample_layers_requires_find_layers():
    """Test that downsample_layers raises an error when called before find_layers."""

    mock_data = mocker.mock_layers(
        2,
        600,
        30,
        [{"height": 1000, "height_std": 10, "sky_cov_frac": 1.0, "period": 100, "amplitude": 0}],
    )
    chunk = CeiloChunk(mock_data)
    with raises(AmpycloudError):
        chunk.downsample_layers()

    chunk.find_slices()
    chunk.find_groups()
    with raises(AmpycloudError):
        chunk.downsample_layers()


def test_downsample_layers_disabled_by_default():
    """Test that downsampling is disabled by default and acts as a no-op."""

    mock_data = mocker.mock_layers(
        2,
        600,
        30,
        [
            {"height": 1000, "height_std": 10, "sky_cov_frac": 0.5, "period": 100, "amplitude": 0},
            {"height": 1600, "height_std": 10, "sky_cov_frac": 0.5, "period": 100, "amplitude": 0},
        ],
    )
    chunk = CeiloChunk(mock_data)
    chunk.find_slices()
    chunk.find_groups()
    chunk.find_layers()

    layers_before = chunk.layers.copy()
    assert chunk.prms["DOWNSAMPLING_PRMS"]["min_sep_vals"] is None
    chunk.downsample_layers()
    pd.testing.assert_frame_equal(chunk.layers, layers_before)


@mark.parametrize(
    "heights,min_sep_vals,min_sep_lims,nlayers_expected",
    [
        param([250.0, 800.0, 1200.0], [250, 1000], [10000], 3, id="gt min sep"),
        param([250.0, 500.0, 1200.0], [250, 1000], [10000], 3, id="eq min sep"),
        param([250.0, 350.0, 1200.0], [250, 1000], [10000], 2, id="lt min sep single merge"),
        param([250.0, 350.0, 500.0], [250, 1000], [10000], 2, id="multiple overlaps no second merge"),
        param([250.0, 350.0, 400.0], [250, 1000], [10000], 1, id="multiple overlaps with second merge"),
        param([1000.0, 1600.0, 2200.0], [500, 1000], [5000], 3, id="altitude dependent below threshold"),
        param([6000.0, 6600.0, 7800.0], [500, 1000], [5000], 2, id="altitude dependent above threshold"),
    ],
)
def test_downsample_layers_merging(
    heights: list[float],
    min_sep_vals: list[float],
    min_sep_lims: list[float],
    nlayers_expected: int,
):
    """Test iterative altitude-dependent merging in downsample_layers."""

    fake_hits = [h for h in heights for _ in range(50)]
    n_tot = len(fake_hits)
    fake_data = pd.DataFrame(
        {
            "ceilo": pd.Series(["Ceilometer.PO"] * n_tot, dtype=pd.StringDtype()),
            "dt": np.arange(-n_tot * 10, 0, 10, dtype=np.float64),
            "height": np.array(fake_hits, dtype=np.float64),
            "type": np.ones(n_tot, dtype=int),
        }
    )
    chunk = CeiloChunk(
        fake_data,
        prms={"DOWNSAMPLING_PRMS": {"min_sep_vals": min_sep_vals, "min_sep_lims": min_sep_lims}},
    )
    chunk.data["layer_id"] = [idx + 1 for idx in range(len(heights)) for _ in range(50)]
    chunk.metarize(which="layers")

    chunk.downsample_layers()

    assert chunk.n_layers == nlayers_expected
    assert len(chunk.layers) == nlayers_expected

    # Every pair of adjacent final layers must satisfy the altitude-dependent separation
    base_heights = chunk.layers["height_base"].to_numpy()
    for lower_h, upper_h in zip(base_heights[:-1], base_heights[1:]):
        req_sep = chunk._get_min_sep_for_height(float(upper_h), min_sep_lims=min_sep_lims, min_sep_vals=min_sep_vals)
        assert upper_h - lower_h >= req_sep

    # Calling downsample_layers again with the same parameters must be idempotent
    layers_after_first = chunk.layers.copy()
    chunk.downsample_layers()
    pd.testing.assert_frame_equal(chunk.layers, layers_after_first)


def test_downsample_layers_recomputes_metar_and_deduplicates_hits():
    """Test that merged layers deduplicate simultaneous hits from the same ceilometer."""

    dts = np.arange(-1200, 0, 30, dtype=np.float64)
    n_steps = len(dts)
    fake_data = pd.DataFrame(
        {
            "ceilo": pd.Series(["ceilo1"] * (2 * n_steps), dtype=pd.StringDtype()),
            "dt": np.concatenate([dts, dts]),
            "height": np.concatenate([np.full(n_steps, 1000.0), np.full(n_steps, 1400.0)]),
            "type": np.concatenate([np.ones(n_steps, dtype=int), np.full(n_steps, 2, dtype=int)]),
        }
    )
    chunk = CeiloChunk(fake_data)
    chunk.find_slices()
    chunk.find_groups()
    chunk.find_layers()
    assert chunk.n_layers == 2

    chunk.downsample_layers(min_sep_vals=[500], min_sep_lims=[])

    assert chunk.n_layers == 1
    assert chunk.layers.loc[0, "n_hits"] == n_steps
    assert chunk.layers.loc[0, "perc"] == 100.0
    assert chunk.layers.loc[0, "okta"] == 8
    assert chunk.layers.loc[0, "height_base"] == 1000.0
    assert chunk.metar_msg() == "OVC010"


def test_downsample_layers_no_clouds():
    """Test downsampling when no cloud hits are present."""

    mock_data = mocker.mock_layers(
        2,
        600,
        30,
        [{"height": 1000, "height_std": 10, "sky_cov_frac": 0, "period": 100, "amplitude": 0}],
    )
    chunk = CeiloChunk(mock_data, prms={"DOWNSAMPLING_PRMS": {"min_sep_vals": [500]}})
    chunk.find_slices()
    chunk.find_groups()
    chunk.find_layers()
    chunk.downsample_layers()

    assert chunk.n_layers == 0
    assert chunk.metar_msg() == "NCD"


def test_downsample_layers_respects_excluded_ceilo():
    """Test that base height recalculation during downsampling respects EXCLUDE_FOR_BASE_HEIGHT_CALC."""

    dts = np.arange(-300, 0, 10, dtype=np.float64)
    n_steps = len(dts)
    # Layer 1: ceilo1 at 1000 ft, ceilo2 at 800 ft (excluded)
    # Layer 2: ceilo1 at 1300 ft, ceilo2 at 1300 ft
    # Layer 3: ceilo1 at 1500 ft, ceilo2 at 1500 ft
    # With BASE_LVL_HEIGHT_PERC=50 and ceilo2 excluded:
    #   base(L1)=1000, base(L2)=1300, base(L3)=1500; min_sep=400 merges L1+L2 -> merged base ~1150,
    #   then L3 (1500) is 350 < 400 -> merges all 3. Without excluding ceilo2, L1 base=800 so L1+L2 diff=500 >= 400!
    fake_data = pd.DataFrame(
        {
            "ceilo": pd.Series(
                ["ceilo1"] * n_steps + ["ceilo2"] * n_steps + ["ceilo1"] * n_steps + ["ceilo1"] * n_steps,
                dtype=pd.StringDtype(),
            ),
            "dt": np.concatenate([dts, dts, dts - 400.0, dts - 800.0]),
            "height": np.concatenate(
                [
                    np.full(n_steps, 1000.0),
                    np.full(n_steps, 800.0),
                    np.full(n_steps, 1300.0),
                    np.full(n_steps, 1500.0),
                ]
            ),
            "type": np.ones(4 * n_steps, dtype=int),
        }
    )
    chunk = CeiloChunk(
        fake_data,
        prms={
            "BASE_LVL_HEIGHT_PERC": 50,
            "EXCLUDE_FOR_BASE_HEIGHT_CALC": ["ceilo2"],
            "DOWNSAMPLING_PRMS": {"min_sep_vals": [400], "min_sep_lims": []},
        },
    )
    chunk.data["layer_id"] = [1] * (2 * n_steps) + [2] * n_steps + [3] * n_steps
    chunk.metarize(which="layers")
    chunk.downsample_layers()

    assert chunk.n_layers == 1
    assert chunk.layers.loc[0, "height_base"] == 1300.0


@mark.parametrize(
    "min_sep_vals,min_sep_lims",
    [
        param([], [], id="empty vals"),
        param([250, 1000], [], id="too few lims"),
        param([250, 1000], [5000, 10000], id="too many lims"),
        param([-100], [], id="negative val"),
        param([250, 500, 1000], [10000, 5000], id="decreasing lims"),
        param([250, 500, 1000], [5000, 5000], id="duplicate lims"),
        param(500, [], id="non-list vals"),
        param([float("nan")], [], id="nan val"),
        param([float("inf")], [], id="inf val"),
        param([True], [], id="bool val"),
        param(["250"], [], id="str val"),
        param([250, 1000], [float("nan")], id="nan lim"),
        param([250, 1000], [float("inf")], id="inf lim"),
        param([250, 1000], [False], id="bool lim"),
    ],
)
def test_downsample_layers_invalid_prms(min_sep_vals, min_sep_lims):
    """Test that invalid downsampling separation parameters raise AmpycloudError."""

    mock_data = mocker.mock_layers(
        2,
        600,
        30,
        [{"height": 1000, "height_std": 10, "sky_cov_frac": 1.0, "period": 100, "amplitude": 0}],
    )
    chunk = CeiloChunk(
        mock_data,
        prms={"DOWNSAMPLING_PRMS": {"min_sep_vals": min_sep_vals, "min_sep_lims": min_sep_lims}},
    )
    chunk.find_slices()
    chunk.find_groups()
    chunk.find_layers()

    with raises(AmpycloudError):
        chunk.downsample_layers()
