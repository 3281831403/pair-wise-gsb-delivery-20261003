from amaranth import *
from amaranth.hdl import Array
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out


__all__ = ["Scoreboard"]


class Scoreboard(wiring.Component):
    """Track in-flight and committed results keyed by a location.

    The scoreboard keeps a fixed number ``depth`` of slots. A slot records one
    result definition for a location together with the generation in which that
    definition was produced. Results are resolved for a location from the most
    recent legal definition; definitions abandoned through ``kill_*`` never feed
    later reads, even if they happen to carry the same data.

    Each location owns a monotonically increasing generation counter: every new
    definition allocated to a location consumes the next generation. The
    generation travels with the definition through the pipeline and identifies
    completions and abandonments. Because the generation, rather than the data
    value, identifies a definition, two generations producing the same value
    stay distinguishable.

    All state is held in registers, so the component is fully synchronous,
    synthesizable without latches, and its in-flight storage stays bounded by
    ``depth`` regardless of how long an entry is kept waiting.
    """

    def __init__(self, *, locations, depth, gen_width=8):
        if not isinstance(depth, int) or depth <= 0:
            raise ValueError("depth must be a positive integer, not {!r}".format(depth))
        if not isinstance(locations, int) or locations <= 0:
            raise ValueError("locations must be a positive integer, not {!r}".format(locations))
        if not isinstance(gen_width, int) or gen_width <= 0:
            raise ValueError("gen_width must be a positive integer, not {!r}".format(gen_width))

        self.locations = locations
        self.depth     = depth
        self.gen_width = gen_width

        loc_width = max(1, Shape.cast(range(locations)).width)
        loc_shape = unsigned(loc_width)
        gen_shape = unsigned(gen_width)

        super().__init__({
            # Allocation of a new in-flight definition.
            "alloc_en":    In(1),
            "alloc_rdy":   Out(1),
            "alloc_loc":   In(loc_shape),
            "alloc_slot":  Out(range(depth)),
            "alloc_gen":   Out(gen_shape),

            # Completion (acceptance) of an in-flight definition.
            "cmpl_en":     In(1),
            "cmpl_slot":   In(range(depth)),
            "cmpl_gen":    In(gen_shape),
            "cmpl_data":   In(32),
            "cmpl_accept": Out(1),

            # Abandon a definition (a mispredicted branch or a flush).
            "kill_en":     In(1),
            "kill_slot":   In(range(depth)),
            "kill_gen":    In(gen_shape),

            # Read of the value currently defined for a location. ``look_hit``
            # means a confirmed value is available; ``look_pending`` means a
            # newer, not yet confirmed definition exists. A pending definition
            # never reports fabricated data, so a reader waits on ``pending``.
            "look_loc":    In(loc_shape),
            "look_hit":    Out(1),
            "look_pending": Out(1),
            "look_data":   Out(32),
            "look_gen":    Out(gen_shape),

            # Public occupancy state. The level counts stored definitions and
            # never grows with the time an entry is kept waiting.
            "full":        Out(1),
            "empty":       Out(1),
            "level":       Out(range(depth + 1)),
        })

    def elaborate(self, platform):
        m = Module()

        depth     = self.depth
        gen_shape = unsigned(self.gen_width)

        slot_valid = Signal(depth)
        slot_loc   = Array(Signal.like(self.alloc_loc) for _ in range(depth))
        slot_gen   = Array(Signal(gen_shape) for _ in range(depth))

        # One committed (latest accepted) definition per location.
        comm_valid = Signal(self.locations)
        comm_gen   = Array(Signal(gen_shape) for _ in range(self.locations))
        comm_data  = Array(Signal(32) for _ in range(self.locations))

        # Per-location generation, advanced on every new definition.
        loc_gen = Array(Signal(gen_shape) for _ in range(self.locations))

        # ---- allocation -----------------------------------------------------

        # ---- abandonment (computed early so reclaim feeds allocation) ------
        #
        # A slot reclaimed this cycle (by completion or abandonment) is free for
        # an allocation in the very same cycle.
        kill_match = Signal()
        m.d.comb += kill_match.eq(
            slot_valid.bit_select(self.kill_slot, 1)
            & (slot_gen[self.kill_slot] == self.kill_gen)
        )
        kill_fire = Signal()
        m.d.comb += kill_fire.eq(self.kill_en & kill_match)

        free_mask    = Signal(depth)
        alloc_onehot = Signal(depth)
        alloc_index  = Signal(range(depth))

        reclaim_onehot = Signal(depth)
        # ``alloc_candidates`` additionally includes slots reclaimed this cycle,
        # enabling a reclaim and a reallocation to share a single clock edge.
        alloc_candidates = Signal(depth)
        m.d.comb += [
            free_mask.eq(~slot_valid),
            alloc_candidates.eq(free_mask | reclaim_onehot),
            alloc_onehot.eq(alloc_candidates & (-alloc_candidates)),
        ]
        for index in range(depth):
            with m.If(alloc_onehot.bit_select(index, 1)):
                m.d.comb += alloc_index.eq(index)

        alloc_fire = Signal()
        alloc_generation = Signal(gen_shape)
        m.d.comb += [
            alloc_fire.eq(self.alloc_en & alloc_candidates.bool()),
            self.alloc_rdy.eq(alloc_candidates.bool()),
            self.alloc_slot.eq(alloc_index),
            alloc_generation.eq(loc_gen[self.alloc_loc] + 1),
            self.alloc_gen.eq(alloc_generation),
        ]

        # ---- completion -----------------------------------------------------

        cmpl_match = Signal()
        m.d.comb += cmpl_match.eq(
            slot_valid.bit_select(self.cmpl_slot, 1)
            & (slot_gen[self.cmpl_slot] == self.cmpl_gen)
        )
        cmpl_fire = Signal()
        m.d.comb += [
            cmpl_fire.eq(self.cmpl_en & cmpl_match),
            self.cmpl_accept.eq(cmpl_fire),
        ]

        cmpl_onehot = Signal(depth)
        kill_onehot = Signal(depth)
        for index in range(depth):
            m.d.comb += [
                cmpl_onehot.bit_select(index, 1).eq(cmpl_fire & (self.cmpl_slot == index)),
                kill_onehot.bit_select(index, 1).eq(kill_fire & (self.kill_slot == index)),
            ]
        m.d.comb += reclaim_onehot.eq(cmpl_onehot | kill_onehot)

        # ---- per-slot register updates -------------------------------------

        for index in range(depth):
            is_alloc = alloc_fire & alloc_onehot.bit_select(index, 1)
            is_cmpl  = cmpl_fire & (self.cmpl_slot == index)
            is_kill  = kill_fire & (self.kill_slot == index)

            # A reclaimed slot may be reallocated in the same cycle, so decide
            # occupancy from whether a new definition takes the slot. An
            # abandoned definition leaves the committed value untouched; an
            # accepted one updates it below.
            with m.If(is_alloc):
                m.d.sync += [
                    slot_valid.bit_select(index, 1).eq(1),
                    slot_loc[index].eq(self.alloc_loc),
                    slot_gen[index].eq(alloc_generation),
                ]
            with m.Elif(is_kill | is_cmpl):
                m.d.sync += slot_valid.bit_select(index, 1).eq(0)

        # The per-location generation advances together with the allocation so
        # the next definition of this location gets a fresh generation.
        with m.If(alloc_fire):
            m.d.sync += loc_gen[self.alloc_loc].eq(alloc_generation)

        # ---- committed definition per location ------------------------------

        for location in range(self.locations):
            loc_match = cmpl_fire & (slot_loc[self.cmpl_slot] == location)
            with m.If(loc_match):
                m.d.sync += [
                    comm_valid.bit_select(location, 1).eq(1),
                    comm_gen[location].eq(self.cmpl_gen),
                    comm_data[location].eq(self.cmpl_data),
                ]

        # ---- lookup ---------------------------------------------------------

        match_mask = Signal(depth)
        for index in range(depth):
            m.d.comb += match_mask.bit_select(index, 1).eq(
                slot_valid.bit_select(index, 1)
                & (slot_loc[index] == self.look_loc)
            )

        # Among in-flight definitions of the location, the greatest generation
        # is the newest one and is always still pending (accepted definitions
        # release their slot immediately). A priority prefix chain, rather than
        # a self-referencing assignment, selects it without a combinational loop.
        newer_seen   = Array(Signal(name=f"newer_seen_{i}") for i in range(depth))
        newer_gen    = Array(Signal(gen_shape, name=f"newer_gen_{i}") for i in range(depth))
        newer_index  = Array(Signal(range(depth), name=f"newer_index_{i}") for i in range(depth))

        for index in range(depth):
            is_match = match_mask.bit_select(index, 1)
            if index == 0:
                m.d.comb += [
                    newer_seen[index].eq(is_match),
                    newer_gen[index].eq(slot_gen[index]),
                    newer_index[index].eq(index),
                ]
            else:
                prev_seen = newer_seen[index - 1]
                take = is_match & (~prev_seen | (slot_gen[index] > newer_gen[index - 1]))
                m.d.comb += [
                    newer_seen[index].eq(prev_seen | is_match),
                    newer_gen[index].eq(Mux(
                        take, slot_gen[index], newer_gen[index - 1])),
                    newer_index[index].eq(Mux(
                        take, index, newer_index[index - 1])),
                ]

        newest_seen  = newer_seen[depth - 1]
        newest_index = newer_index[depth - 1]
        newest_gen   = newer_gen[depth - 1]

        m.d.comb += [
            self.look_pending.eq(newest_seen),
            self.look_gen.eq(Mux(newest_seen, newest_gen, comm_gen[self.look_loc])),
        ]

        # While a newer definition is pending the reader must wait: ``look_hit``
        # stays low and no stale or fabricated value is presented as current.
        # Otherwise the last committed definition of the location, if any, is
        # the confirmed value.
        with m.If(newest_seen):
            m.d.comb += [
                self.look_hit.eq(0),
                self.look_data.eq(0),
            ]
        with m.Elif(comm_valid.bit_select(self.look_loc, 1)):
            m.d.comb += [
                self.look_hit.eq(1),
                self.look_data.eq(comm_data[self.look_loc]),
            ]
        with m.Else():
            m.d.comb += [
                self.look_hit.eq(0),
                self.look_data.eq(0),
            ]

        # ---- occupancy ------------------------------------------------------

        level = Signal(range(depth + 1))
        # A slot is reclaimed by either abandonment or acceptance. Allocation and
        # reclamation can target different slots in the same cycle; count the net
        # change so the level always equals the number of live in-flight entries.
        reclaim_fire = Signal()
        m.d.comb += reclaim_fire.eq(kill_fire | cmpl_fire)
        with m.If(reclaim_fire & ~alloc_fire):
            m.d.sync += level.eq(level - 1)
        with m.Elif(alloc_fire & ~reclaim_fire):
            m.d.sync += level.eq(level + 1)

        m.d.comb += [
            self.level.eq(level),
            self.full.eq(level == depth),
            self.empty.eq(level == 0),
        ]

        return m
