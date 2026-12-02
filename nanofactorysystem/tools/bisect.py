##########################################################################
# Copyright (c) 2024 Reinhard Caspary                                    #
# <reinhard.caspary@phoenixd.uni-hannover.de>                            #
# This program is free software under the terms of the MIT license.      #
##########################################################################
#
# The class Locator which is used for a fine localisation of the low or
# high interface of the photoresin layer on a sample substrate in the Laser
# Nanofactory system.
#
# T205 (2026-12-02, safety): once the bisection has reached the requested
# resolution, the reported range is exposed once more and accepted only if
# that confirmation exposure is a hit. A miss or an ambiguous result
# reopens the search; after maxRetries failed confirmations the search
# stops without a result (Layer.scan then raises LayerDetectionError).
#
##########################################################################

import logging
import random

from nanofactorysystem.parameter import Interface, Result, flex_round

class Locator:

    """ Fine resin layer interface locator class. This iterator class will deliver parameter
    tuples z,dz for external laser scan and focus detection. The result (hit, miss, or ambiguous)
    of each focus detection must be registered using the method register(). The detection starts
    at a given initial z range containing the requested interface and uses a modified bisection
    algorithm to reduce the uncertainty range dz until it reaches a given resolution. Before each
    step, the z range is increased by a factor based on the parameter beta (0.5 = standard bisection,
    1.0 = no reduction). In contrast to the standard algorithm, this allows it to recover from
    dectection errors.

    Safety rule (T205): the search does not end with the bisection. When the range has reached the
    resolution, one more exposure of exactly that range is requested (``confirming`` is True). Only
    a hit confirms the interface and finishes the search. A miss or an ambiguous result widens the
    range by ``1 / beta**2`` around the same centre and the bisection continues. After
    ``max_retries`` failed confirmations the iteration stops without a result: ``finished`` stays
    False and ``failure`` describes the reason. """

    def __init__(self, z, dz, zmin, zmax, interface, beta, jitter, resolution, logger=None,
                 max_retries=3):

        """ Initialize a Locator object. """

        # Store logger
        self.log = logger or logging

        # Initial scanning parameters and scan range limits
        self.z = float(z)
        self.dz = abs(float(dz))
        self.zmin = float(zmin)
        self.zmax = float(zmax)
        assert (self.zmin < self.zmax)
        assert (self.z > self.zmin and self.z < self.zmax)
        assert (self.dz < self.zmax - self.zmin)

        # Resin layer interface to be detected (low or high)
        assert (isinstance(interface, Interface))
        assert (interface == Interface.LOW or interface == Interface.HIGH)
        self.interface = interface

        # Expansion factor for the stabilized bisection algorithm
        self.beta = abs(float(beta))
        assert (self.beta >= 0.5 and self.beta < 1.0)

        # Jitter factor for scanning positions relative to beta
        jitter = abs(float(jitter))
        assert (jitter >= 0 and jitter < 1.0)
        self.jitter = jitter * (self.beta - 0.5)

        # Upper limit for the uncertainty of the interface position
        self.resolution = abs(float(resolution))

        # Store initial scanning parameters as meta-data
        self.z_start = self.z
        self.dz_start = self.dz

        # Confirmation state (T205): number of allowed failed confirmations, number of failed
        # confirmations so far, exposure count, index of the confirming exposure, failure reason
        self.max_retries = int(max_retries)
        assert (self.max_retries >= 0)
        self.retries = 0
        self.exposures = 0
        self.confirmed = False
        self.confirm_exposure = None
        self.failure = None

    def clip(self, z):

        """ Clip given position to a value in the range [self.zmin, self.zmax]. """

        assert (self.zmax > self.zmin)
        z = float(z)
        z = min(self.zmax, z)
        z = max(self.zmin, z)
        return z

    def __iter__(self):

        """ Return iterator object. """

        return self

    def __next__(self):

        """ Yield next scan parameters using a modified bisection algorithm. Instead
        of just splitting the current range in two parts, the current range is expanded
        based on the factor beta."""

        if self.finished or self.failure is not None:
            raise StopIteration

        # Confirmation exposure of exactly the range to be reported (no jitter)
        if self.confirming:
            return self.z, self.dz

        # Add jitter to current range center
        z = self.z + random.uniform(-0.5, 0.5) * self.jitter * self.dz

        # In case of low interface scan the lower half of the current range
        if self.interface == Interface.LOW:
            z_low = self.clip(self.z - self.beta * self.dz)
            z_high = z

        # In case of high interface scan the upper half of the current range
        else:
            z_low = z
            z_high = self.clip(self.z + self.beta * self.dz)

        # Yield the next scan parameters
        z = 0.5 * (z_high + z_low)
        dz = z_high - z_low
        return z, dz

    def other_range(self, z, dz):

        if self.interface == Interface.LOW:
            z_low = z + 0.5*dz
            z_high = self.clip(self.z + self.beta * self.dz)
        else:
            z_low = self.clip(self.z - self.beta * self.dz)
            z_high = z - 0.5*dz

        z = 0.5 * (z_high + z_low)
        dz = z_high - z_low
        return z, dz

    def register(self, z, dz, result):

        """ Replace current by scanned range in case of a detected focus, replace by
        other range, if no focus was detected. Nothing is changed in case of an
        ambiguous result. """

        index = self.exposures
        self.exposures += 1

        # Result of a confirmation exposure (T205)
        if self.confirming:
            if result == Result.HIT:
                self.confirmed = True
                self.confirm_exposure = index
                return
            self.retries += 1
            if self.retries > self.max_retries:
                self.failure = (f"interface {self.interface.name.lower()} not confirmed: "
                                f"{self.retries} confirmation exposures of {self.status()} without a hit "
                                f"(last: {result.name.lower()})")
                self.log.error(f"Locator: {self.failure}")
                return
            self.log.warning(f"Locator: confirmation exposure {self.status()} -> {result.name.lower()}, "
                             f"reopening the search (retry {self.retries} of {self.max_retries})")
            self.reopen()
            return

        if result == Result.HIT:
            self.z, self.dz = z, dz
        elif result == Result.MISS:
            self.z, self.dz = self.other_range(z, dz)

    def reopen(self):

        """ Widen the current range by 1 / beta**2 around its centre after a failed confirmation,
        so that at least one more bisection step follows before the next confirmation. """

        dz = max(self.dz, self.resolution) / self.beta ** 2
        z_low = self.clip(self.z - 0.5 * dz)
        z_high = self.clip(self.z + 0.5 * dz)
        self.z = 0.5 * (z_high + z_low)
        self.dz = z_high - z_low

    def status(self):

        """ Return human-readable status string. """

        return "%g [%g]" % flex_round(self.z, self.dz)

    def __str__(self):

        """ Return human-readable object representation. """

        return f"Locator({self.interface.name.lower()}): {self.status()}"

    @property
    def resolved(self):

        """ True, if the uncertainty range of the interface position is less
        or equal the requested resolution. """

        return self.dz <= self.resolution

    @property
    def confirming(self):

        """ True, if the next exposure is the confirmation of the resolved range (T205). """

        return self.resolved and not self.confirmed and self.failure is None

    @property
    def finished(self):

        """ True, if the interface position is resolved and confirmed by a hit (T205). """

        return self.resolved and self.confirmed

    def result(self):

        """ Return the location result dictionary. """

        assert (self.finished)

        return {
            "zStart": self.z_start,
            "dzStart": self.dz_start,
            "zMin": self.zmin,
            "zMax": self.zmax,
            "z": self.z,
            "dz": self.dz,
            "interface": self.interface.name.lower(),
            "beta": self.beta,
            "jitter": self.jitter,
            "resolution": self.resolution,
            "confirmed": self.confirmed,
            "confirmExposure": self.confirm_exposure,
            "confirmRetries": self.retries,
            "maxRetries": self.max_retries,
        }
