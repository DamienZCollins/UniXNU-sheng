// SPDX-License-Identifier: BSD-2-Clause-Patent
// Public section of the paired macOS NativeLegacyDisplay. Called off the
// standby and DPU locks, under the display work loop's gate.
    unsigned shengCadence = 0;
    bool setShengCadence(unsigned hz) {
        if ((hz != 60u && hz != 120u) || !primary || !directOn || !vsyncTimer ||
            !gopHwVblank || panelPowerOff || systemSleepingNow()) return false;
        const unsigned previous = __atomic_load_n(&shengCadence, __ATOMIC_ACQUIRE);
        if (previous == hz && vsyncHz == hz) return true;
        uint64_t nextInterval = 0;
        nanoseconds_to_absolutetime(1000000000ull / hz, &nextInterval);
        if (!nextInterval) return false;
        __atomic_store_n(&shengCadence, hz, __ATOMIC_RELEASE);
        if (!native_legacy_set_refresh_properties(this)) {
            __atomic_store_n(&shengCadence, previous, __ATOMIC_RELEASE);
            (void)native_legacy_set_refresh_properties(this);
            return false;
        }
        vsyncHz = hz;
        vsyncInterval = nextInterval;
        vsyncNext = mach_absolute_time() + nextInterval;
        vsyncPllAnchor = 0;
        periodEst.reset();
        measuredPeriod = 0;
        lastConfirmedLatchAbs = 0;
        native_legacy_vsync_observed(4, hz);
        return true;
    }
