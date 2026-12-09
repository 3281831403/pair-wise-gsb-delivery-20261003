Pulse-density modulation
########################

.. py:module:: amaranth.lib.dither

The :mod:`amaranth.lib.dither` module provides a first-order sigma-delta
pulse-density generator. It converts an unsigned setting into a one-bit
output whose average duty cycle is the setting divided by
:py:`2**width`.


.. autoclass:: Dither
