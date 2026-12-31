/* SPDX-License-Identifier: GPL-2.0-only */
/* Use the component's real HFI queues, firmware model and platform ops. */
#define main pinned_main
#include "core_host.c"
#undef main

static bool watchdog;
static unsigned scheduled;

static void record_recovery(void *ctx, unsigned ms)
{
    assert(ms == QCOM_IRIS_RECOVERY_MS);
    ++scheduled;
    recovery(ctx, ms);
}

static bool board_wait(void *ctx, unsigned ms)
{
    (void)ctx;
    assert(ms == QCOM_IRIS_RESPONSE_TIMEOUT_MS && !signalled && irq_enabled);
    assert(core.state == QcomIrisCoreStarting);
    assert(qcom_iris_core_init(&core) == -EBUSY);  /* another open while the waiter dropped the lock */
    if (watchdog) {
        const unsigned before = scheduled;
        irq_enabled = false;
        assert(!interrupt(1u << 3));
        assert(!interrupt(1u << 3));
        assert(signalled && scheduled == before);
    } else {
        assert(interrupt(1u << 2));
    }
    const bool result = signalled;
    signalled = false;  /* VideoProbe.cpp consumes the signal on return. */
    return result;
}

int main(void)
{
    struct qcom_iris_core_ops platform = ops;
    platform.wait_init = board_wait;
    platform.schedule_recovery = record_recovery;
    qcom_iris_core_setup(&core, &platform, &vpu, &queues, sfr, 0x26400000, 4);
    for (unsigned i = 0; i < 2; ++i) {
        trace[0] = 0;
        mode = i ? Silent : Refuse;
        assert(qcom_iris_core_init(&core) == (i ? -ETIMEDOUT : -EIO));
        assert(!strcmp(trace, "ctrl-on hw-on irq-on load hwmode unload hw-off ctrl-off irq-off "));
        assert(core.state == QcomIrisCoreDeinit && !core.powered && !irq_enabled && !scheduled);
        mode = Answer;
        assert(!qcom_iris_core_init(&core) && core.powered && irq_enabled);
        qcom_iris_core_recover(&core);
        assert(!core.recoveries && core.state == QcomIrisCoreInit);
        qcom_iris_core_deinit(&core);
    }
    trace[0] = 0;
    watchdog = true;
    assert(qcom_iris_core_init(&core) == -EIO);
    assert(core.state == QcomIrisCoreError && core.powered && !irq_enabled && scheduled == 1);
    watchdog = false;
    qcom_iris_core_recover(&core);
    assert(core.state == QcomIrisCoreInit && core.recoveries == 1 && irq_enabled);
    irq_enabled = false;
    assert(!interrupt(1u << 3) && !signalled && scheduled == 2);  /* no init waiter */
    assert(!interrupt(1u << 3) && !signalled && scheduled == 2);
    qcom_iris_core_recover(&core);
    qcom_iris_core_recover(&core);
    assert(core.state == QcomIrisCoreInit && core.recoveries == 2 && irq_enabled);
    qcom_iris_core_deinit(&core);
    assert(!core.powered && !irq_enabled && !core.usage);
    puts("PASS refused and silent init retry, overlapping open, watchdog during and after init, stale recovery");
    return 0;
}
