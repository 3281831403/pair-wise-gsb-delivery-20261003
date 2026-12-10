#
# This file is part of LiteSATA.
#
# Copyright (c) 2015-2024 Florent Kermarrec <florent@enjoy-digital.fr>
# Copyright (c) 2017 Johan Klockars <Johan.Klockars@hasselblad.com>
# Copyright (c) 2016 Olof Kindgren <olof.kindgren@gmail.com>
# SPDX-License-Identifier: BSD-2-Clause

from litex.gen import *

from litesata.common import *

from litex.gen.genlib.misc import WaitTimer

# LiteSATAPHYCtrl ----------------------------------------------------------------------------------

class LiteSATAPHYCtrl(LiteXModule):
    """SATA PHY Controller

    Manages link reset/initialization and OOB sequence.

    This modules is mainly a state machine that:
    - Commands and checks transceivers reset/initialization.
    - Manages the SATA OOB sequence with the device.
    - Wait for link to be stable before declaring it ready.
    - Re-initialize the link when invalid data are received.

    The state machine is robust enough to handle hot plug/ power off/on sequences of the device
    # without reseting the FPGA core.
    """
    def __init__(self, trx, crg, clk_freq):
        self.clk_freq = clk_freq
        self.ready    = Signal()
        self.sink     = sink   = stream.Endpoint(phy_description(32))
        self.source   = source = stream.Endpoint(phy_description(32))
        self.misalign = Signal()
        self.tx_idle  = Signal()
        self.rx_reset = Signal()
        self.tx_reset = Signal()
        self.rx_idle  = Signal()
        # Software enable: when low the controller must stop issuing new training requests and
        # keep the link electrically quiet, independently of the recovery timers. Held high by
        # default so a standalone controller keeps running; the PHY drives it from its enable.
        self.enable   = Signal(reset=1)

        # # #

        # Always transmitting / receiving.
        self.comb += source.valid.eq(1)
        self.comb += sink.ready.eq(1)

        # Retry / Align count/timers.
        # Their `wait` strobes are only asserted by the enable-guarded FSM states, so while
        # disabled the counters stay reloaded: a disable interval neither completes an in-progress
        # timeout nor adds any wait to the following fresh attempt.
        self.retry_timer = retry_timer = WaitTimer(self.us(10000))
        self.align_timer = align_timer = WaitTimer(self.us(873))
        align_count = Signal(4)

        # Drive Transceiver/CRG idle/reset from internal logic.
        self.sync += trx.tx_idle.eq(self.tx_idle)
        self.sync += crg.rx_reset.eq(self.rx_reset)
        self.sync += crg.tx_reset.eq(self.tx_reset)

        # TX polarity: alternate on each attempt (0, 1, 0...). Kept out of the FSM since the timers
        # reset it (a NextValue would be cleared at each retry).
        tx_polarity_next   = Signal()
        tx_polarity_update = Signal()
        self.sync += If(tx_polarity_update,
            trx.tx_polarity.eq(tx_polarity_next),
            tx_polarity_next.eq(~tx_polarity_next),
        )

        # FSM.
        self.fsm = fsm = ResetInserter()(FSM(reset_state="RESET"))
        self.comb += fsm.reset.eq(retry_timer.done | align_timer.done)
        # Explicit software disable: hold the transceiver quiet and abandon the current training
        # attempt. Every state funnels here while enable is low; re-enabling restarts the whole
        # OOB sequence from RESET, so the new round never resumes a previous attempt even when the
        # timing happens to match.
        fsm.act("DISABLED",
            self.tx_idle.eq(1),
            trx.rx_cdrhold.eq(1),
            self.rx_reset.eq(1),
            self.tx_reset.eq(1),
            If(self.enable,
                NextState("RESET")
            )
        )
        fsm.act("RESET",
            self.tx_idle.eq(1),
            trx.rx_cdrhold.eq(1),
            self.rx_reset.eq(1),
            self.tx_reset.eq(1),
            NextState("AWAIT-CRG-RESET")
        )
        fsm.act("AWAIT-CRG-RESET",
            self.tx_idle.eq(1),
            trx.rx_cdrhold.eq(1),
            NextValue(align_count, 4-1),
            If(trx.ready,
                # Set RX polarity to 0 (we don't know it at this point).
                NextValue(trx.rx_polarity, 0),
                # Alternate TX polarity on each retry.
                tx_polarity_update.eq(1),
                NextState("COMINIT")
            )
        )
        fsm.act("COMINIT",
            self.tx_idle.eq(1),
            trx.rx_cdrhold.eq(1),
            trx.tx_cominit_stb.eq(1),
            If(trx.tx_cominit_ack & ~trx.rx_cominit_stb,
                NextState("AWAIT-COMINIT")
            )
        )
        fsm.act("AWAIT-COMINIT",
            self.tx_idle.eq(1),
            trx.rx_cdrhold.eq(1),
            retry_timer.wait.eq(1),
            If(trx.rx_cominit_stb,
                NextState("AWAIT-NO-COMINIT")
            )
        )
        fsm.act("AWAIT-NO-COMINIT",
            self.tx_idle.eq(1),
            trx.rx_cdrhold.eq(1),
            retry_timer.wait.eq(1),
            If(~trx.rx_cominit_stb,
                NextState("CALIBRATE")
            )
        )
        fsm.act("CALIBRATE",
            self.tx_idle.eq(1),
            trx.rx_cdrhold.eq(1),
            NextState("COMWAKE"),
        )
        fsm.act("COMWAKE",
            self.tx_idle.eq(1),
            trx.rx_cdrhold.eq(1),
            trx.tx_comwake_stb.eq(1),
            If(trx.tx_comwake_ack,
                NextState("AWAIT-COMWAKE")
            )
        )
        fsm.act("AWAIT-COMWAKE",
            self.tx_idle.eq(1),
            trx.rx_cdrhold.eq(1),
            retry_timer.wait.eq(1),
            If(trx.rx_comwake_stb,
                NextState("AWAIT-NO-COMWAKE")
            )
        )
        fsm.act("AWAIT-NO-COMWAKE",
            self.tx_idle.eq(1),
            trx.rx_cdrhold.eq(1),
            If(~trx.rx_comwake_stb,
                NextState("AWAIT-ALIGN")
            )
        )
        fsm.act("AWAIT-ALIGN",
            trx.rx_cdrhold.eq(1),
            source.data.eq(0x4a4a4a4a),  # D10.2
            source.charisk.eq(0b0000),
            align_timer.wait.eq(1),
            If(~trx.rx_idle,
                If(sink.valid & (self.sink.charisk == 0b0001) & (self.sink.data == primitives["ALIGN"]),
                    NextValue(trx.rx_polarity, 0),
                    NextState("SEND-ALIGN")
                ),
                If(sink.valid & (self.sink.charisk == 0b0001) & (self.sink.data == primitives["ALIGN_N"]),
                    NextValue(trx.rx_polarity, 1),
                    NextState("SEND-ALIGN")
                ),
            )
        )
        fsm.act("SEND-ALIGN",
            align_timer.wait.eq(1),
            source.data.eq(primitives["ALIGN"]),
            source.charisk.eq(0b0001),
            If(sink.valid & (sink.charisk == 0b0001),
                If(sink.data[0:8] == 0x7c,
                    NextValue(align_count, align_count - 1),
                ).Else(
                    NextValue(align_count, 4-1),
                )
            ),
            If(align_count == 0,
                NextState("READY")
            )
        )

        # Wait alignment stability for 5ms before declaring ctrl is ready, reset the RX part of
        # the transceiver when misalignment is detected.
        stability_timer = WaitTimer(5e-3*clk_freq)
        self.submodules += stability_timer

        fsm.act("READY",
            source.data.eq(primitives["SYNC"]),
            source.charisk.eq(0b0001),
            stability_timer.wait.eq(1),
            self.ready.eq(stability_timer.done),
            If(self.rx_idle,
                NextState("RESET"),
            ).Elif(self.misalign,
                self.rx_reset.eq(1),
                NextState("RESET_RX")
            )
        )
        fsm.act("RESET_RX",
            If(trx.ready,
                NextState("READY")
            )
        )

        self._enable_fsm = fsm
        self._enable_guarded_states = set()
        self._guard_states_with_enable()

    def _guard_states_with_enable(self):
        # Apply the software-enable guard to every FSM state. A subclass that replaces state
        # actions (the ECP5 controller) goes through replace_guarded_state so its overrides stay
        # guarded too. While disabled, each active state is forced into DISABLED instead of
        # running its actions, so no OOB strobe, no ALIGN/SYNC traffic and no state progress can
        # be observed on the line. The timers' wait signals are only asserted from within these
        # guarded actions, hence stay low while disabled and their counters reload: re-enabling
        # always starts a fresh round, with no inherited deadline and no state accumulated across
        # enable/disable cycles.
        #
        # The disable check must be a sibling condition: an If(...).Else() would attach the else
        # clause to the innermost If already present in the state's actions.
        fsm = self._enable_fsm
        for state, actions in list(self._enable_fsm.actions.items()):
            if state == "DISABLED":
                continue
            self._guard_state(state, actions)

    def _guard_state(self, state, actions):
        self._enable_fsm.actions[state] = [
            If(~self.enable,
                NextState("DISABLED")
            ),
            If(self.enable,
                *actions
            ),
        ]
        self._enable_guarded_states.add(state)

    def replace_guarded_state(self, state, actions):
        # Used by subclasses that override a state after construction: replaces the raw actions
        # and re-applies the enable guard in one step, so the state is never left unguarded.
        self._guard_state(state, actions)

    def us(self, t):
        clk_period_us = 1e6/self.clk_freq
        return ceil(t/clk_period_us)

# LiteSATAPHYLinkMonitor ---------------------------------------------------------------------------

class LiteSATAPHYLinkMonitor(LiteXModule):
    """Debounced link up/down events derived from the PHY ready signal.

    link_up rises as soon as ready is asserted (ready already includes the controller's stability
    time) and falls only once ready has stayed low for down_cycles, so the short re-initializations
    performed by the controller (misalignment, idle retries) do not generate events while a device
    unplug does. connect/disconnect are single-cycle pulses (EventSourcePulse compatible).
    """
    def __init__(self, ready, down_cycles):
        self.link_up    = Signal()
        self.connect    = Signal()
        self.disconnect = Signal()

        # # #

        self.timer = timer = WaitTimer(down_cycles)
        link_up_d = Signal()
        self.comb += timer.wait.eq(~ready)
        self.sync += [
            If(ready,
                self.link_up.eq(1)
            ).Elif(timer.done,
                self.link_up.eq(0)
            ),
            link_up_d.eq(self.link_up),
            self.connect.eq(self.link_up & ~link_up_d),
            self.disconnect.eq(~self.link_up & link_up_d),
        ]
