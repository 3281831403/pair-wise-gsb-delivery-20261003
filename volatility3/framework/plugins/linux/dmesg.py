"""Linux kernel log view with printk ring sequence metadata."""

from volatility3.plugins.linux import kmsg


class Dmesg(kmsg.Kmsg):
    """Linux kernel log buffer view.

    This is an alias for the enhanced ``linux.kmsg.Kmsg`` view.  It exposes the
    printk sequence number, descriptor state, and partial-read gaps by default.
    """
