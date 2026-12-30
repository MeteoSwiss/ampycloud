"""
Copyright (c) 2021-2026 MeteoSwiss, contributors listed in AUTHORS.

Distributed under the terms of the 3-Clause BSD License.

SPDX-License-Identifier: BSD-3-Clause

Module contains: the CeiloChunk data class
"""

# Import from Python
from typing import Optional, Union
import logging
import copy
import numpy as np
import pandas as pd

# Import from this package
from .data import AbstractChunk
from .errors import AmpycloudError
from .logger import log_func_call
from .metarize import MetarizeMixin
from . import scaler, cluster, layer
from .utils import utils

# Instantiate the module logger
logger = logging.getLogger(__name__)


class CeiloChunk(AbstractChunk, MetarizeMixin):
    """Child class for timeseries of Ceilometers hits, referred to as data 'chunks'.

    This class essentially gathers all the data and processing methods under one roof.

    WARNING:
        Some of these methods are actually intended to be used in order ... Some safety mechanisms
        have been put in place to ensure this actually happens, but still ...

        You've been warned.

    """

    @log_func_call(logger)
    def __init__(
        self,
        data: pd.DataFrame,
        prms: Optional[dict] = None,
        geoloc: Optional[str] = None,
        ref_dt: Optional[str] = None,
    ) -> None:
        """CeiloChunk init method.

        Args:
            data (pd.DataFrame): the input data. See above for details.
            prms (dict, optional): dictionnary of ampycloud algorithm parameters.
            geoloc (str, optional): name of the geolocation of the observations.
            ref_dt (str, optional): reference date and time of the observations, corresponding to
                Delta t = 0. Defaults to None.

        The input data is required to be a pandas DataFrame with 4 columns described in
        CeiloChunk.DATA_COLS, i.e. :
        ::

            ['ceilo', 'dt', 'height', 'type']

        Specifically:

            - ``ceilo``: contains names/ids of the ceilometer associated to the measurements,
              **as str**. This is important to derive correct sky coverage percentage when combining
              data from more than 1 ceilometer, in case ceilometers report multiple hits at the
              same time.

            - ``dt``: time delta between the (planned) METAR issuances time and the
              hit time in s, **as float**. This should typically be a negative number (because
              METARs are assembled using *existing=past* ceilometer observations).

            - ``height``: cloud base hit height in ft above aerodrome level (aal), **as float**.
              The cloud base height computed by the ceilometer.

            - ``type``: cloud hit type, **as int**. A value n>0 indicates that the hit is the n-th
              (from the ground) that was reported by this specific ceilometer for this specific
              timestep. A value of n=-1 indicates that the cloud hit corresponds to a Vertical
              Visibility hit.

        Note:
            For now, geoloc and ref_dt serve no purposes other than improving the diagnostic plots.
            This is also why ref_dt is a str, such that users can specify it however they please.

        """

        # Call the Parent class init
        super().__init__(data, prms=prms, geoloc=geoloc, ref_dt=ref_dt)

        # For now, we have no slices, no groups, and no layers identified
        self._slices: Optional[pd.DataFrame] = None
        self._groups: Optional[pd.DataFrame] = None
        self._layers: Optional[pd.DataFrame] = None

    @log_func_call(logger)
    def data_rescaled(
        self,
        dt_mode: Optional[str] = None,
        height_mode: Optional[str] = None,
        dt_kwargs: Optional[dict] = None,
        height_kwargs: Optional[dict] = None,
    ) -> pd.DataFrame:
        """Returns a copy of the data, rescaled according to the provided parameters.

        Args:
            dt_mode (str, optional): scaling rule for the time deltas. Defaults to None.
            height_mode (str, optional): scaling rule for the heights. Defaults to None.
            dt_kwargs (dict, optional): dict of arguments to be fed to the chosen dt scaling
                routine. Defaults to None.
            height_kwargs (dict, optinal): dict of arguments to be fed to the chosen height scaling
                routine. Defaults to None.

        Returns:
            pd.DataFrame: a copy of the data, rescaled.

        Note:
            The kwargs approach was inspired by the reply from Jonathan Eunice on
            `SO <https://stackoverflow.com/questions/26534134>`_.

        """

        # Deal with the default NoneType
        if dt_kwargs is None:
            dt_kwargs = {}
        if height_kwargs is None:
            height_kwargs = {}

        # Make a deep copy of the data, to avoid messing it up
        out = copy.deepcopy(self.data)

        # Deal with the dt first
        out["dt"] = scaler.apply_scaling(out["dt"], dt_mode, **dt_kwargs)

        # Then the heights
        out["height"] = scaler.apply_scaling(out["height"], height_mode, **height_kwargs)

        return out

    @property
    def ceilos(self) -> list:
        """The list of all ceilometers included in the data chunk.

        Returns:
            list of str: the list of ceilo names.
        """
        return list(np.unique(self.data["ceilo"]))

    @property
    def max_hits_per_layer(self) -> int:
        """The maximum number of ceilometer hits possible for a given layer, given the chunk data.

        Returns:
            int: the max number of ceilometer hit for a layer. Divide by len(self.ceilos) to get
            the **average** max number of hits per ceilometer per layer (remember: not all
            ceilometers may have the same number of timestamps over the chunk time period !).

        This is the total number of **unique** timesteps from all ceilometers considered.

        Note:
            This value assumes that a layer can contain only 1 hit per ceilometer per timestep,
            i.e. 2 simultaneous hits from a given ceilometer can **never** belong to the same cloud
            layer.

        """

        # For each ceilometer, count the number of individual time stamps ...
        out = [len(np.unique(self.data[self.data["ceilo"] == ceilo]["dt"])) for ceilo in self.ceilos]

        # ... and sum these to get the result I want.
        return int(np.sum(out))

    def _calculate_base_height_for_selection(
        self,
        data_indexer,  # type: pd.Series[bool]
    ) -> float:
        """Calculate the cloud base height for a selection of data.

        Args:
            data_indexer (pd.Series(dtype=bool)): Boolean series with which we
                want to select the data for which we want to calculate the base height.

        Returns:
            float: The base height of the given data selection.

        """
        # Start computing the base height
        # First, compute which points should be considered in terms of lookback time
        return utils.calc_base_height(
            self.data.sort_values("dt").loc[data_indexer]["height"].values,
            self.prms["BASE_LVL_LOOKBACK_PERC"],
            self.prms["BASE_LVL_HEIGHT_PERC"],
        )

    @staticmethod
    def _validate_min_sep_prms(
        min_sep_lims: list[Union[int, float]],
        min_sep_vals: list[Union[int, float]],
        lims_name: str = "MIN_SEP_LIMS",
        vals_name: str = "MIN_SEP_VALS",
    ) -> None:
        """Validate altitude-dependent minimum separation parameters.

        Args:
            min_sep_lims (list): Height thresholds separating the ``min_sep_vals`` bins.
            min_sep_vals (list): Minimum separation values for each height bin.
            lims_name (str, optional): Parameter name used in error messages for limits.
            vals_name (str, optional): Parameter name used in error messages for values.

        Raises:
            AmpycloudError: If parameters are not lists, ``min_sep_vals`` is empty,
                ``len(min_sep_lims) != len(min_sep_vals) - 1``, any separation value is
                negative, or ``min_sep_lims`` is not strictly increasing.

        """
        if not isinstance(min_sep_vals, list) or not isinstance(min_sep_lims, list):
            raise AmpycloudError(
                f'"{lims_name}" and "{vals_name}" must be lists. '
                f"Got {lims_name}={min_sep_lims!r} and {vals_name}={min_sep_vals!r}."
            )
        if len(min_sep_vals) == 0:
            raise AmpycloudError(f'"{vals_name}" must contain at least one value. Got {min_sep_vals}.')
        if len(min_sep_lims) != len(min_sep_vals) - 1:
            raise AmpycloudError(
                f'"{lims_name}" must have one less item than "{vals_name}".'
                f"Got {lims_name} {min_sep_lims} "
                f"and {vals_name} {min_sep_vals}.",
            )
        if any(
            isinstance(val, bool) or not isinstance(val, (int, float, np.number)) or not np.isfinite(val) or val < 0
            for val in min_sep_vals
        ):
            raise AmpycloudError(f'"{vals_name}" values must be finite and non-negative. Got {min_sep_vals}.')
        if any(
            isinstance(lim, bool) or not isinstance(lim, (int, float, np.number)) or not np.isfinite(lim)
            for lim in min_sep_lims
        ):
            raise AmpycloudError(f'"{lims_name}" values must be finite numbers. Got {min_sep_lims}.')
        if any(b <= a for a, b in zip(min_sep_lims, min_sep_lims[1:])):
            raise AmpycloudError(f'"{lims_name}" must be strictly increasing. Got {min_sep_lims}.')

    def _get_min_sep_for_height(
        self,
        height: float,
        min_sep_lims: Optional[list[Union[int, float]]] = None,
        min_sep_vals: Optional[list[Union[int, float]]] = None,
    ) -> float:
        """Get the minimum separation for a given height.

        Args:
            height (float): The height for which we want to know the minimum
                separation.
            min_sep_lims (list, optional): Height thresholds separating the separation bins.
                Defaults to ``self.prms["MIN_SEP_LIMS"]``.
            min_sep_vals (list, optional): Minimum separation values for each height bin.
                Defaults to ``self.prms["MIN_SEP_VALS"]``.

        Returns:
            float: The minimum separation for the given height.

        Raises:
            AmpycloudError: If the length of ``min_sep_lims`` is not one less than
                ``min_sep_vals``, if any separation value is negative, or if ``min_sep_lims``
                is not strictly increasing.

        """
        lims = self.prms["MIN_SEP_LIMS"] if min_sep_lims is None else min_sep_lims
        vals = self.prms["MIN_SEP_VALS"] if min_sep_vals is None else min_sep_vals
        self._validate_min_sep_prms(lims, vals)

        min_sep_val_id = int(np.searchsorted(lims, height))
        min_sep = float(vals[min_sep_val_id])
        logger.info("Height: %.1f", height)
        logger.info("min_sep value: %.1f", min_sep)
        return min_sep

    @log_func_call(logger)
    def find_slices(self) -> None:
        """Identify general height slices in the chunk data. Intended as the first stage towards
        the identification of cloud layers.

        Important:
            The "parameters" of this function are all set in self.prms['SLICING_PRMS'].

        """

        # Get a scaled **copy** of the data to feed the clustering algorithm
        tmp = self.data_rescaled(
            dt_mode="shift-and-scale",
            dt_kwargs={"scale": self.prms["SLICING_PRMS"]["dt_scale"]},
            height_mode=self.prms["SLICING_PRMS"]["height_scale_mode"],
            height_kwargs=self.prms["SLICING_PRMS"]["height_scale_kwargs"],
        )

        # What are the valid points ?
        valids = tmp["height"].notna()

        # Add a column to the original data to keep track of the slice id.
        # First, set them all to -1 and force the correct dtype. I hate pandas for this ...
        self.data.loc[:, "slice_id"] = -1
        self.data["slice_id"] = self.data.loc[:, "slice_id"].astype(int)

        # If I have only 1 valid point ...
        if len(valids[valids]) == 1:
            self.data.loc[valids, ["slice_id"]] = 1
        elif len(valids[valids]) > 1:
            # ... run the clustering on them ...
            _, labels = cluster.clusterize(
                tmp[["dt", "height"]][valids].to_numpy(),
                algo="agglomerative",
                **{
                    "linkage": "average",
                    "metric": "manhattan",
                    "distance_threshold": self.prms["SLICING_PRMS"]["distance_threshold"],
                },
            )

            # ... and set the labels in the original data
            self.data.loc[self.data["height"].notna(), ["slice_id"]] = labels
        else:
            # If I get no valid points, do nothing at all
            pass

        # Finally, let's metarize these slices !
        self.metarize(
            which="slices",
        )

    def _merge_close_clusters(
        self,
        which: str,
        min_sep_lims: list[Union[int, float]],
        min_sep_vals: list[Union[int, float]],
        lims_name: str = "MIN_SEP_LIMS",
        vals_name: str = "MIN_SEP_VALS",
    ) -> None:
        """Merge groups or layers whose base heights are closer than the altitude-dependent
        minimum separation.

        Algorithm steps:
            1. Validate separation parameters and calculate preliminary cluster base heights.
            2. Start from the bottom and search for the first two clusters that are too close.
            3. Merge these clusters, recalculate the merged base height, and keep ascending order.
            4. Repeat steps 2 and 3 until all remaining clusters are sufficiently separated.

        The reason this is done iteratively is that there can be multiple overlaps.
        In these cases merging two clusters often separates their new (combined)
        base height far enough from the base height of the next cluster above.
        Doing the merging all at once would thus lead to unwanted overgrouping.

        Attention: This method only updates cluster IDs in ``self.data``, not amounts.
        Call :py:meth:`metarize` afterwards to recompute cloud amounts and statistics.

        """
        self._validate_min_sep_prms(min_sep_lims, min_sep_vals, lims_name=lims_name, vals_name=vals_name)

        prelim, cids = self._setup_sligrolay_pdf(which)
        if len(prelim) <= 1:
            return

        prelim = self._calculate_sligrolay_base_height(which, prelim, cids)
        prelim = prelim.sort_values("height_base").reset_index(drop=True)

        id_col = which[:-1] + "_id"

        while len(prelim) > 1:
            min_seps = prelim["height_base"].apply(
                self._get_min_sep_for_height,
                min_sep_lims=min_sep_lims,
                min_sep_vals=min_sep_vals,
            )
            base_height_diffs = prelim["height_base"].diff()
            # create a boolean series to select values, fillna is necessary as
            # first entry of diff will be nan
            lt_min_sep_indexer = (base_height_diffs < min_seps).fillna(False)
            if not lt_min_sep_indexer.any():
                break

            # start with the two lowest clusters that are too close
            idx = int(prelim[lt_min_sep_indexer].index[0])
            # diff() assigns h[k] - h[k-1] to k, so merge clusters k and k-1 into k-1
            lower_cid = prelim["cluster_id"].iloc[idx - 1]
            upper_cid = prelim["cluster_id"].iloc[idx]
            self.data.loc[self.data[id_col] == upper_cid, id_col] = lower_cid

            # drop the merged upper cluster and reset index so there are no gaps
            prelim = prelim.drop(index=idx).reset_index(drop=True)

            # recalculate base height for the merged cluster and maintain ascending height order
            prelim.iloc[idx - 1, prelim.columns.get_loc("height_base")] = self._calculate_cluster_base_height(
                which, lower_cid
            )
            prelim = prelim.sort_values("height_base").reset_index(drop=True)

    def _merge_close_groups(self) -> None:
        """Merge groups that are closer than the minimum separation at their
        respective heights.

        Attention: This method only recalculates height, not amount! If you want
        to have the amounts of the merged groups you need to either call the private method
        _calculate_cloud_amount or the public metarize() method.

        """
        self._merge_close_clusters(
            "groups",
            self.prms["MIN_SEP_LIMS"],
            self.prms["MIN_SEP_VALS"],
            lims_name="MIN_SEP_LIMS",
            vals_name="MIN_SEP_VALS",
        )

    def _build_slice_bundles(self) -> list:
        """Groups overlapping slices into bundles, marking isolated slices as such along the way.

        Returns:
            list: list of slice-index bundles, each bundle being a list of overlapping slice
            indices.

        """
        # Only called after find_groups() has confirmed that slices were already computed.
        assert self._slices is not None

        # Prepare a list of slices that are overlapping with one another.
        slice_bundles: list[list[int]] = []

        # Loop through every slice
        for ind in range(len(self.slices)):
            # Get the entire row of information for the slice
            row = self.slices.iloc[ind]

            # Let's get ready to measure the slice separation above and below with respect to the
            # other ones.
            height_pad = self.prms["GROUPING_PRMS"]["height_pad_perc"] / 100
            m_lim = row["height_min"] - height_pad * row["thickness"]
            p_lim = row["height_max"] + height_pad * row["thickness"]

            # For each other slice below and above, figure out if it is overlapping or not
            seps_m = [
                m_lim < self.slices.iloc[item]["height_max"] + height_pad * self.slices.iloc[item]["thickness"]
                for item in range(ind)
            ]
            seps_p = [
                p_lim > self.slices.iloc[item]["height_min"] - height_pad * self.slices.iloc[item]["thickness"]
                for item in range(ind + 1, len(self.slices), 1)
            ]

            # If the slice is isolated, I can stop here and move on ...
            if not np.any(seps_m) and not np.any(seps_p):
                self._slices.at[ind, "isolated"] = True
                continue

            # If I get to this point, the slice is not isolated ...
            self._slices.at[ind, "isolated"] = False

            # What slices are connected to this one ? This is the list of indices of all the slices
            # that are overlapping with the one currently under scrutiny.
            close_inds = list(np.arange(0, ind, 1)[seps_m]) + list(np.arange(ind + 1, self.n_slices, 1)[seps_p])

            # Let's add this slice to the list of slices it overlaps with ...
            added = False
            # Loop through each existing slice bundle ...
            for gind, bundle in enumerate(slice_bundles):
                # Check if any of the current close slice already belongs to it ...
                if not set(bundle).isdisjoint(close_inds):
                    slice_bundles[gind] += [ind]
                    added = True
                    break
            # If I found no matching slice bundle, create a new one ...
            if not added:
                slice_bundles += [[ind]]

        return slice_bundles

    def _cluster_slice_bundle(self, grp: list) -> None:
        """Runs an Agglomerative Clustering with Single Linkage on a bundle of overlapping
        slices, and assigns the resulting group ids to self.data.

        Args:
            grp (list): indices of the slices belonging to this bundle.

        """

        # Which ceilometer hits belong to this slice bundle ?
        valids = self.data["slice_id"].isin([self.slices.iloc[ind]["cluster_id"] for ind in grp])

        # Rescale these points in dt and height prior to running the single-linkage clustering.
        # dt scaling is provided by the user.
        # height scaling is derived from the smallest fluffiness of the slice bundle.
        grp_height_scale = self.slices.loc[grp, "fluffiness"].min(skipna=True)
        logger.debug("Bundle min. fluffiness: %.1f ft", grp_height_scale)
        # ... and check against the allowed scaling range
        grp_height_scale = np.max([np.min(self.prms["GROUPING_PRMS"]["height_scale_range"]), grp_height_scale])
        grp_height_scale = np.min([np.max(self.prms["GROUPING_PRMS"]["height_scale_range"]), grp_height_scale])
        logger.debug("Bundle height scale: %.1f ft", grp_height_scale)
        # Ready to trigger the data rescaling
        tmp = self.data_rescaled(
            dt_mode="shift-and-scale",
            dt_kwargs={"scale": self.prms["GROUPING_PRMS"]["dt_scale"]},
            height_mode="shift-and-scale",
            height_kwargs={"shift": 0, "scale": grp_height_scale},
        )

        # What are the valid points ?
        valids = tmp["height"].notna() * valids

        # Run the clustering
        nlabels, labels = cluster.clusterize(
            tmp[["dt", "height"]][valids].to_numpy(),
            algo="agglomerative",
            **{"linkage": "single", "metric": "euclidean", "distance_threshold": 1},
        )

        # Based on the clustering, assign each element to a group. The group id is the slice_id
        # to which the majority of the identified (clustered) hits belong.
        for c_ind in range(nlabels):
            cids = self.data[valids]["slice_id"][labels == c_ind]
            self.data.loc[cids.index, "group_id"] = cids.mode()[0]

    @log_func_call(logger)
    def find_groups(self) -> None:
        """Identifies groups of coherent hits accross overlapping slices. Intended as the second
        stage towards the identification of cloud layers.

        Important:
            The "parameters" of this function are all set in self.prms['GROUPING_PRMS'].

        """

        # If slices do not already exists, raise an error
        # This is one of those location where it is expected that groups are found after
        # slices ...
        if self._slices is None:
            raise AmpycloudError("Slicing not yet done. You cannot find groups without " + "finding slices first !")

        # First, make sure that we can keep track of the isolation status of slices.
        self._slices["isolated"] = None

        # Prepare to add the group id to the data frame
        self.data.loc[:, "group_id"] = None

        # Prepare a list of slices that are overlapping with one another.
        slice_bundles = self._build_slice_bundles()

        # At this point, I want to run a Agglomerative Clustering with Single Linkage on each
        # bundle of overlapping slices.
        for grp in slice_bundles:
            self._cluster_slice_bundle(grp)

        # Deal with the points that have not been changed yet (e.g. from isolated slices)
        to_fill = self.data["group_id"].isna()
        self.data.loc[to_fill, "group_id"] = self.data.loc[to_fill, "slice_id"]

        # Now we need to separate layers if they are closer than the set
        # minimum separation
        self._merge_close_groups()
        # Let's metarize the merged groups
        self.metarize(which="groups")

    @log_func_call(logger)
    def find_layers(self) -> None:
        """Identifies individual layers from a list of groups, splitting these in 2 or 3
        (if warranted) *significant* cloud sub-layers. Intended as the third stage towards the
        identification of cloud layers.

        Important:
            The "parameters" of this function are set in self.prms['LAYERING_PRMS'].

        """

        # If groups do not already exists, raise an error
        # This is one of those location where it is expected that layers are found after
        # groups ...
        if self._groups is None:
            raise AmpycloudError("Grouping not yet done. You cannot find layers without " + "finding groups first !")

        # Get ready to add the layering info to the data
        self.data.loc[:, "layer_id"] = None

        # Loop through every group, and look for sub-layers in it ...
        for ind in range(len(self.groups)):
            # Let's extract the heights of all the hits in this group ...
            gro_heights = self.data.loc[
                self.data.loc[:, "group_id"] == self._groups.at[ind, "cluster_id"], "height"
            ].to_numpy()

            # Only look for multiple layers if it is worth it ...
            # 1) Layer density is large enough
            cond1 = self.groups.at[ind, "okta"] < self.prms["LAYERING_PRMS"]["min_okta_to_split"]
            # 2) I have more than 30 valid points (GMM is unstable below this amount).
            cond2 = len(gro_heights[~np.isnan(gro_heights)]) < 30
            # 3) Not all the heights are the same
            cond3 = len(np.unique(gro_heights[~np.isnan(gro_heights)])) == 1
            if cond1 or cond2 or cond3:
                # Add some useful info to the log
                logger.info(
                    "Skipping the layering: <min_okta_to_split [%s] | <30 pts [%s] | 1 value [%s]", cond1, cond2, cond3
                )
                # Here, set ncomp to -1 to show clearly that I did NOT actually check it ...
                self.groups.at[ind, "ncomp"] = -1
                continue

            # Reshape the array in anticipation of the GMM routine ...
            gro_heights = gro_heights.reshape(-1, 1)

            # Identify the minimum layer separation given the overall group base height
            min_sep = self._get_min_sep_for_height(self.groups.at[ind, "height_base"])

            # Handle #78: if the data is comprised of only two distinct heights, only look for
            # up to 2 Gaussian components. Else, up to 3.
            ncomp_max = np.min([len(np.unique(gro_heights[~np.isnan(gro_heights)])), 3])
            logger.debug("Setting ncomp_max to: %i", ncomp_max)

            # And feed them to a Gaussian Mixture Model to figure out how many components it has ...
            ncomp, sub_layers_id, _ = layer.ncomp_from_gmm(
                gro_heights,
                ncomp_max=ncomp_max,
                min_sep=min_sep,
                layer_base_params={
                    "lookback_perc": self.prms["BASE_LVL_LOOKBACK_PERC"],
                    "height_perc": self.prms["BASE_LVL_HEIGHT_PERC"],
                },
                **self.prms["LAYERING_PRMS"]["gmm_kwargs"],
            )

            # Add this info to the log
            logger.debug(" Cluster %s has %i components according to GMM.", {self.groups.at[ind, "code"]}, ncomp)

            # Keep track of what I just found ...
            self.groups.at[ind, "ncomp"] = ncomp

            # If I need to split it, assign suitable layer ids
            if ncomp > 1:
                self.data.loc[self.data.loc[:, "group_id"] == self._groups.at[ind, "cluster_id"], "layer_id"] = (
                    100 + 10 * ind + sub_layers_id
                )

        # Deal with the points that have not been assigned a layer id yet
        to_fill = self.data["layer_id"].isna()
        self.data.loc[to_fill, "layer_id"] = self.data.loc[to_fill, "group_id"]

        # Finally, let's metarize these !
        self.metarize(
            which="layers",
        )

    @log_func_call(logger)
    def downsample_layers(
        self,
        min_sep_vals: Optional[list[Union[int, float]]] = None,
        min_sep_lims: Optional[list[Union[int, float]]] = None,
    ) -> None:
        """Merge final cloud layers whose base heights are closer than an altitude-dependent
        minimum separation, then re-metarize the resulting layers.

        Intended as an optional final stage after :py:meth:`find_layers` to guarantee a
        user-specified minimum vertical separation between all reported cloud layer bases.

        Args:
            min_sep_vals (list, optional): Minimum separation values (in ft) for each altitude bin.
                Defaults to ``self.prms["DOWNSAMPLING_PRMS"]["min_sep_vals"]``. If ``None``,
                downsampling is skipped.
            min_sep_lims (list, optional): Height thresholds (in ft) separating the
                ``min_sep_vals`` bins. Defaults to
                ``self.prms["DOWNSAMPLING_PRMS"]["min_sep_lims"]``.

        Raises:
            AmpycloudError: If :py:meth:`find_layers` has not been executed yet, or if
                ``min_sep_lims`` / ``min_sep_vals`` are invalid.

        """
        if self._layers is None:
            raise AmpycloudError("Layering not yet done. You cannot downsample layers without finding layers first !")

        vals = self.prms["DOWNSAMPLING_PRMS"]["min_sep_vals"] if min_sep_vals is None else min_sep_vals
        if vals is None:
            logger.info("Downsampling disabled (min_sep_vals is None); skipping.")
            return

        lims = self.prms["DOWNSAMPLING_PRMS"]["min_sep_lims"] if min_sep_lims is None else min_sep_lims
        self._merge_close_clusters(
            "layers",
            lims,
            vals,
            lims_name="DOWNSAMPLING_PRMS.min_sep_lims",
            vals_name="DOWNSAMPLING_PRMS.min_sep_vals",
        )
        self.metarize(which="layers")

    @property
    def n_slices(self) -> Union[None, int]:
        """Returns the number of slices identified in the data.

        Returns:
            int: the number of slices
        """

        if "slice_id" not in self.data.columns:
            # This happens if the slicing was not executed yet.
            return None

        return len(np.unique(self.data["slice_id"][self.data["slice_id"] >= 0]))

    @property
    def slices(self) -> pd.DataFrame:
        """Returns a :py:class:`pandas.DataFrame` with information regarding the different slices
        identified by the slicing step."""
        return self._slices

    @property
    def n_groups(self) -> Union[None, int]:
        """Returns the number of groups identified in the data.

        Returns:
            int: the number of groups
        """

        if "group_id" not in self.data.columns:
            # This happens if the grouping was not executed yet.
            return None

        return len(np.unique(self.data["group_id"][self.data["group_id"] >= 0]))

    @property
    def groups(self) -> pd.DataFrame:
        """Returns a :py:class:`pandas.DataFrame` with information regarding the different groups
        identified by the grouping algorithm."""
        return self._groups

    @property
    def n_layers(self) -> Union[None, int]:
        """Returns the number of layers identified in the data.

        Returns:
            int: the number of layers.
        """

        if "layer_id" not in self.data.columns:
            # This happens if the layering did not happen yet
            return None

        return len(np.unique(self.data["layer_id"][self.data["layer_id"] >= 0]))

    @property
    def layers(self) -> pd.DataFrame:
        """Returns a :py:class:`pandas.DataFrame` with information regarding the different layers
        identified by the layering algorithm."""
        return self._layers

    @property
    def clouds_above_msa_buffer(self) -> bool:
        """Returns whether a number of hits exceeding the threshold for 1 okta is detected above
        MSA + MSA_HIT_BUFFER.

        Returns:
            bool: whether high clouds were detected.

        """
        return self._clouds_above_msa_buffer
