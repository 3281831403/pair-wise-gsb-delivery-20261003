#
# This file is part of LiteI2C.
#
# Copyright (c) 2024 Fin Maaß <f.maass@vogl-electronic.com>
# SPDX-License-Identifier: BSD-2-Clause

from migen import *

from migen.genlib.cdc import MultiReg

from litex.gen import *

from litex.soc.interconnect import stream
from litex.soc.interconnect.csr import *

from litei2c.common import *
from litei2c.crossbar import LiteI2CCrossbar
from litei2c.core.master import LiteI2CMaster
from litei2c.monitor import (
    LiteI2CMonitor, LiteI2CBusMonitor, LiteI2CObserver, LiteI2CSniffer, LiteI2CAnalyzer,
    I2CMonitor, I2CBusMonitor, I2CBusObserver, BusMonitor, Monitor, i2c_monitor_layout,
    MONITOR_TYPE_START, MONITOR_TYPE_ADDRESS, MONITOR_TYPE_DATA, MONITOR_TYPE_STOP,
    MONITOR_TYPE_MISSED, MONITOR_TYPE_TRUNCATED,
    MONITOR_EVENT_START, MONITOR_EVENT_ADDRESS, MONITOR_EVENT_DATA, MONITOR_EVENT_STOP,
    MONITOR_EVENT_MISSED, MONITOR_EVENT_TRUNCATED,
    MONITOR_STATE_IDLE, MONITOR_STATE_START, MONITOR_STATE_ADDRESS, MONITOR_STATE_DATA,
    MONITOR_STATE_STOP,
    MONITOR_IDLE, MONITOR_START, MONITOR_ADDRESS, MONITOR_DATA, MONITOR_PARTIAL, MONITOR_STOP,
    EVENT_START, EVENT_ADDRESS, EVENT_DATA, EVENT_STOP, EVENT_MISSED, EVENT_TRUNCATED,
    STATE_IDLE, STATE_START, STATE_ADDRESS, STATE_DATA, STATE_STOP,
)
from litei2c.phy.generic import LiteI2CPHYCore


class LiteI2CCore(Module):
    def __init__(self):
        self.source = stream.Endpoint(i2c_core2phy_layout)
        self.sink   = stream.Endpoint(i2c_phy2core_layout)
        self.active = Signal()


class LiteI2C(LiteXModule):
    """I2C Controller wrapper.

    The ``LiteI2C`` class provides a wrapper that can instantiate ``LiteI2CMaster`` and connect it to the PHY.

    Access to PHY can be shared via crossbar.

    Parameters
    ----------
    sys_clk_freq : int
        Frequency of the system clock, or of the ``clock_domain`` clock when it is not "sys" (the
        PHY then runs in ``clock_domain`` and this frequency sets its SCL dividers).

    phy : Module
        Module or object that contains PHY stream interfaces and a active signal to connect
        the ``LiteI2C`` to. If not provided, it will be created automatically based on the pads.
    
    pads : Object
        I2C pads description.

    clock_domain : str
        Name of LiteI2C clock domain (PHY), registers are in sys (stream CDC in the crossbar).

    with_master : bool
        Enables register-operated I2C master controller.

    i2c_master_tx_fifo_depth : int
        Depth of the ``LiteI2CMaster`` TX FIFO (transfer requests).

    i2c_master_rx_fifo_depth : int
        Depth of the ``LiteI2CMaster`` RX FIFO (transfer statuses and read data).

    with_irq : bool
        Adds the ``LiteI2CMaster`` ``ev`` interrupt (RX FIFO not empty), exposed as ``self.ev``.

    with_monitor : bool
        Adds a passive ``LiteI2CMonitor`` on the SCL/SDA inputs, exposed as ``self.monitor``.
        The monitor never drives the pads and does not change the bus waveform.

    monitor_depth : int
        Fixed capture window of the monitor, in records.
    """
    autocsr_exclude = {"ev"}

    def __init__(self, sys_clk_freq, phy=None, pads=None, clock_domain="sys",
        with_master=True, i2c_master_tx_fifo_depth=1, i2c_master_rx_fifo_depth=1, with_irq = False,
        with_monitor=False, monitor_depth=32, **kwargs):

        for alias in ("with_bus_monitor", "with_i2c_monitor", "with_i2c_bus_monitor",
                      "with_observer", "with_sniffer", "monitor"):
            if alias in kwargs:
                with_monitor = kwargs.pop(alias)
        for alias in ("monitor_window", "monitor_max_events", "monitor_depth", "depth", "window"):
            if alias in kwargs:
                monitor_depth = kwargs.pop(alias)

        if phy is None:
            if pads is None:
                raise ValueError("Either phy or pads must be provided.")
            self.phy = phy = LiteI2CPHYCore(pads, clock_domain, sys_clk_freq)


        self.crossbar = crossbar = LiteI2CCrossbar(clock_domain)

        # PHY active (in the PHY clock domain).
        if clock_domain != "sys":
            self.specials += MultiReg(crossbar.active, phy.active, clock_domain)
        else:
            self.comb += phy.active.eq(crossbar.active)

        if with_master:
            self.master = master = LiteI2CMaster(
                tx_fifo_depth = i2c_master_tx_fifo_depth,
                rx_fifo_depth = i2c_master_rx_fifo_depth,
                with_irq = with_irq)
            port_master = crossbar.get_port(master.active)
            self.comb += [
                port_master.source.connect(master.sink),
                master.source.connect(port_master.sink),
            ]
            if hasattr(master, "ev"):
                self.ev = master.ev

        if clock_domain != "sys":
            self.comb += [
                crossbar.tx_cdc.source.connect(phy.sink),
                phy.source.connect(crossbar.rx_cdc.sink),
            ]
        else:
            self.comb += [
                crossbar.master.source.connect(phy.sink),
                phy.source.connect(crossbar.master.sink),
            ]

        if with_monitor:
            if hasattr(phy, "clkgen") and hasattr(phy, "sda_i"):
                # Tap the levels already sampled by the PHY (split pads and tristate pads both
                # reach the monitor through these signals).
                self.monitor = LiteI2CMonitor(
                    scl         = phy.clkgen.scl_i,
                    sda         = phy.sda_i,
                    clock_domain = "sys",
                    depth       = monitor_depth,
                    synchronize = (clock_domain != "sys"),
                    with_irq    = with_irq,
                )
            elif pads is not None:
                self.monitor = LiteI2CMonitor(
                    pads         = pads,
                    clock_domain = "sys",
                    depth        = monitor_depth,
                    synchronize  = (clock_domain != "sys"),
                    with_irq     = with_irq,
                )
            else:
                raise ValueError("with_monitor needs a PHY with SCL/SDA inputs or pads.")
            if with_irq and not hasattr(self, "ev"):
                self.ev = self.monitor.ev

    def add_i2c_device(self, i2c_device):
        port = self.crossbar.get_port(i2c_device.active)
        self.comb += [
            port.source.connect(i2c_device.sink),
            i2c_device.source.connect(port.sink),
        ]
        
