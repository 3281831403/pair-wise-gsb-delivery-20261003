import unittest

from amaranth import *
from amaranth.sim import *

from minerva.scoreboard import Scoreboard


class ScoreboardTestCase(unittest.TestCase):
    def simulate(self, testbench):
        if not hasattr(self, "dut"):
            self.dut = Scoreboard(locations=4, depth=3, gen_width=4)
        sim = Simulator(self.dut)
        sim.add_clock(1e-6)
        sim.add_testbench(testbench)
        sim.run()

    async def _allocate(self, ctx, location):
        ctx.set(self.dut.alloc_en, 1)
        ctx.set(self.dut.alloc_loc, location)
        slot = ctx.get(self.dut.alloc_slot)
        generation = ctx.get(self.dut.alloc_gen)
        await ctx.tick()
        ctx.set(self.dut.alloc_en, 0)
        return slot, generation

    async def _complete(self, ctx, slot, generation, data):
        ctx.set(self.dut.cmpl_en, 1)
        ctx.set(self.dut.cmpl_slot, slot)
        ctx.set(self.dut.cmpl_gen, generation)
        ctx.set(self.dut.cmpl_data, data)
        accept = ctx.get(self.dut.cmpl_accept)
        await ctx.tick()
        ctx.set(self.dut.cmpl_en, 0)
        return accept

    async def _kill(self, ctx, slot, generation):
        ctx.set(self.dut.kill_en, 1)
        ctx.set(self.dut.kill_slot, slot)
        ctx.set(self.dut.kill_gen, generation)
        await ctx.tick()
        ctx.set(self.dut.kill_en, 0)

    async def _look(self, ctx, location):
        ctx.set(self.dut.look_loc, location)
        await ctx.tick()
        return (ctx.get(self.dut.look_hit),
                ctx.get(self.dut.look_pending),
                ctx.get(self.dut.look_data),
                ctx.get(self.dut.look_gen))

    def test_empty_location_is_not_a_zero_result(self):
        async def testbench(ctx):
            hit, pending, data, generation = await self._look(ctx, 0)
            self.assertEqual((hit, pending, data), (0, 0, 0))
            self.assertEqual(ctx.get(self.dut.empty), 1)
            self.assertEqual(ctx.get(self.dut.level), 0)

        self.simulate(testbench)

    def test_zero_value_is_distinguishable_from_empty(self):
        async def testbench(ctx):
            slot, generation = await self._allocate(ctx, 0)

            hit, pending, data, look_gen = await self._look(ctx, 0)
            self.assertEqual((hit, pending, data), (0, 1, 0))

            self.assertEqual(await self._complete(ctx, slot, generation, 0), 1)
            hit, pending, data, look_gen = await self._look(ctx, 0)
            self.assertEqual((hit, pending, data), (1, 0, 0))
            self.assertEqual(look_gen, generation)

        self.simulate(testbench)

    def test_newest_definition_wins_and_generations_distinguish_equal_values(self):
        async def testbench(ctx):
            slot_a, gen_a = await self._allocate(ctx, 1)
            self.assertEqual(await self._complete(ctx, slot_a, gen_a, 0xAAAA), 1)

            # A second definition of the same location carries an equal value but
            # a distinct generation.
            slot_b, gen_b = await self._allocate(ctx, 1)
            self.assertNotEqual(gen_a, gen_b)
            self.assertEqual(await self._complete(ctx, slot_b, gen_b, 0xAAAA), 1)

            hit, pending, data, look_gen = await self._look(ctx, 1)
            self.assertEqual((hit, pending, data), (1, 0, 0xAAAA))
            self.assertEqual(look_gen, gen_b)

        self.simulate(testbench)

    def test_pending_newer_definition_does_not_leak_old_or_fabricated_data(self):
        async def testbench(ctx):
            slot_a, gen_a = await self._allocate(ctx, 2)
            self.assertEqual(await self._complete(ctx, slot_a, gen_a, 0x1111), 1)

            # Newer definition is still pending: the reader must wait rather than
            # treat the older value as the current definition.
            slot_b, gen_b = await self._allocate(ctx, 2)
            hit, pending, data, look_gen = await self._look(ctx, 2)
            self.assertEqual((hit, pending, data, look_gen), (0, 1, 0, gen_b))

            self.assertEqual(await self._complete(ctx, slot_b, gen_b, 0x2222), 1)
            hit, pending, data, look_gen = await self._look(ctx, 2)
            self.assertEqual((hit, pending, data, look_gen), (1, 0, 0x2222, gen_b))

        self.simulate(testbench)

    def test_abandoned_generation_is_never_used_even_with_equal_data(self):
        async def testbench(ctx):
            slot_a, gen_a = await self._allocate(ctx, 3)
            self.assertEqual(await self._complete(ctx, slot_a, gen_a, 0x3333), 1)

            slot_b, gen_b = await self._allocate(ctx, 3)
            await self._kill(ctx, slot_b, gen_b)

            # The abandoned generation is gone; the older committed value stands.
            hit, pending, data, look_gen = await self._look(ctx, 3)
            self.assertEqual((hit, pending, data, look_gen), (1, 0, 0x3333, gen_a))

            # A late completion of the abandoned generation must be rejected.
            self.assertEqual(await self._complete(ctx, slot_b, gen_b, 0x3333), 0)
            hit, pending, data, look_gen = await self._look(ctx, 3)
            self.assertEqual((hit, pending, data, look_gen), (1, 0, 0x3333, gen_a))

        self.simulate(testbench)

    def test_stale_completion_after_slot_reuse_is_rejected(self):
        async def testbench(ctx):
            slot_a, gen_a = await self._allocate(ctx, 0)
            await self._kill(ctx, slot_a, gen_a)

            # The freed slot is reallocated to a new definition with a new gen.
            slot_b, gen_b = await self._allocate(ctx, 0)
            self.assertEqual(slot_b, slot_a)
            self.assertNotEqual(gen_a, gen_b)

            # Completion carrying the old generation must not overwrite the new one.
            self.assertEqual(await self._complete(ctx, slot_a, gen_a, 0xDEAD), 0)
            hit, pending, _, look_gen = await self._look(ctx, 0)
            self.assertEqual((hit, pending, look_gen), (0, 1, gen_b))

            self.assertEqual(await self._complete(ctx, slot_b, gen_b, 0xBEEF), 1)
            hit, pending, data, look_gen = await self._look(ctx, 0)
            self.assertEqual((hit, pending, data, look_gen), (1, 0, 0xBEEF, gen_b))

        self.simulate(testbench)

    def test_independent_locations_do_not_block_each_other(self):
        async def testbench(ctx):
            slot0, gen0 = await self._allocate(ctx, 0)
            slot1, gen1 = await self._allocate(ctx, 1)
            slot2, gen2 = await self._allocate(ctx, 2)

            # All three slots are occupied; a fourth allocation is not granted.
            ctx.set(self.dut.alloc_en, 1)
            ctx.set(self.dut.alloc_loc, 3)
            self.assertEqual(ctx.get(self.dut.alloc_rdy), 0)
            self.assertEqual(ctx.get(self.dut.full), 1)
            await ctx.tick()
            ctx.set(self.dut.alloc_en, 0)

            # Completing one entry frees a slot without disturbing the others.
            self.assertEqual(await self._complete(ctx, slot1, gen1, 7), 1)
            slot3, gen3 = await self._allocate(ctx, 3)
            self.assertIn(slot3, (slot0, slot1, slot2))

            for slot, generation, location, value in (
                (slot0, gen0, 0, 10),
                (slot2, gen2, 2, 20),
                (slot3, gen3, 3, 30),
            ):
                self.assertEqual(await self._complete(ctx, slot, generation, value), 1)
                hit, pending, data, look_gen = await self._look(ctx, location)
                self.assertEqual((hit, pending, data, look_gen),
                                 (1, 0, value, generation))

        self.simulate(testbench)

    def test_back_to_back_allocation_at_one_per_cycle(self):
        async def testbench(ctx):
            for location in range(self.dut.depth):
                slot, generation = await self._allocate(ctx, location)
                self.assertEqual(ctx.get(self.dut.level), location + 1)
                self.assertEqual(generation, 1)
            self.assertEqual(ctx.get(self.dut.full), 1)

        self.simulate(testbench)

    def test_allocation_reuses_slot_freed_in_same_cycle(self):
        dut = Scoreboard(locations=4, depth=1, gen_width=4)

        async def testbench(ctx):
            # Fill the only slot so the next allocation must wait for a reclaim.
            ctx.set(dut.alloc_en, 1)
            ctx.set(dut.alloc_loc, 0)
            slot = ctx.get(dut.alloc_slot)
            generation = ctx.get(dut.alloc_gen)
            await ctx.tick()
            ctx.set(dut.alloc_en, 0)
            await ctx.tick()
            self.assertEqual(ctx.get(dut.level), 1)
            self.assertEqual(ctx.get(dut.alloc_rdy), 0)

            # Complete the in-flight definition and immediately allocate a new
            # one; the freed slot must be reallocated in the same cycle.
            ctx.set(dut.cmpl_en, 1)
            ctx.set(dut.cmpl_slot, slot)
            ctx.set(dut.cmpl_gen, generation)
            ctx.set(dut.cmpl_data, 0x9)
            ctx.set(dut.alloc_en, 1)
            ctx.set(dut.alloc_loc, 1)
            self.assertEqual(ctx.get(dut.cmpl_accept), 1)
            self.assertEqual(ctx.get(dut.alloc_rdy), 1)
            new_slot = ctx.get(dut.alloc_slot)
            new_gen = ctx.get(dut.alloc_gen)
            await ctx.tick()
            ctx.set(dut.cmpl_en, 0)
            ctx.set(dut.alloc_en, 0)

            self.assertEqual(new_slot, slot)
            self.assertEqual(ctx.get(dut.level), 1)

            # The old definition was committed; the new one is pending.
            ctx.set(dut.look_loc, 0)
            await ctx.tick()
            self.assertEqual((ctx.get(dut.look_hit), ctx.get(dut.look_pending),
                              ctx.get(dut.look_data), ctx.get(dut.look_gen)),
                             (1, 0, 0x9, generation))
            ctx.set(dut.look_loc, 1)
            await ctx.tick()
            self.assertEqual((ctx.get(dut.look_hit), ctx.get(dut.look_pending),
                              ctx.get(dut.look_gen)),
                             (0, 1, new_gen))

        sim = Simulator(dut)
        sim.add_clock(1e-6)
        sim.add_testbench(testbench)
        sim.run()

    def test_completion_and_allocation_in_same_cycle_keep_level_stable(self):
        async def testbench(ctx):
            slot0, gen0 = await self._allocate(ctx, 0)
            slot1, gen1 = await self._allocate(ctx, 1)
            self.assertEqual(ctx.get(self.dut.level), 2)

            # Complete location 0 and allocate location 2 in the very same cycle.
            ctx.set(self.dut.cmpl_en, 1)
            ctx.set(self.dut.cmpl_slot, slot0)
            ctx.set(self.dut.cmpl_gen, gen0)
            ctx.set(self.dut.cmpl_data, 0x55)
            ctx.set(self.dut.alloc_en, 1)
            ctx.set(self.dut.alloc_loc, 2)
            self.assertEqual(ctx.get(self.dut.cmpl_accept), 1)
            self.assertEqual(ctx.get(self.dut.alloc_rdy), 1)
            await ctx.tick()
            ctx.set(self.dut.cmpl_en, 0)
            ctx.set(self.dut.alloc_en, 0)

            self.assertEqual(ctx.get(self.dut.level), 2)

            # The accepted value is committed even though its slot was reclaimed.
            hit, pending, data, generation = await self._look(ctx, 0)
            self.assertEqual((hit, pending, data, generation), (1, 0, 0x55, gen0))

        self.simulate(testbench)

    def test_back_to_back_acceptance_at_one_per_cycle(self):
        async def testbench(ctx):
            slots = []
            for location in range(3):
                slots.append(await self._allocate(ctx, location))

            # Complete one definition per cycle without any fixed bubble.
            for (slot, generation), value in zip(slots, (1, 2, 3)):
                ctx.set(self.dut.cmpl_en, 1)
                ctx.set(self.dut.cmpl_slot, slot)
                ctx.set(self.dut.cmpl_gen, generation)
                ctx.set(self.dut.cmpl_data, value)
                self.assertEqual(ctx.get(self.dut.cmpl_accept), 1)
                await ctx.tick()
            ctx.set(self.dut.cmpl_en, 0)

            for location, value in ((0, 1), (1, 2), (2, 3)):
                hit, pending, data, _ = await self._look(ctx, location)
                self.assertEqual((hit, pending, data), (1, 0, value))

        self.simulate(testbench)

    def test_wait_duration_does_not_change_owner_or_grow_storage(self):
        async def testbench(ctx):
            slot, generation = await self._allocate(ctx, 1)

            # Keep the definition pending for an arbitrary number of cycles.
            for _ in range(5):
                hit, pending, _, look_gen = await self._look(ctx, 1)
                self.assertEqual((hit, pending, look_gen), (0, 1, generation))
                self.assertEqual(ctx.get(self.dut.level), 1)

            self.assertEqual(await self._complete(ctx, slot, generation, 0x4242), 1)
            hit, pending, data, look_gen = await self._look(ctx, 1)
            self.assertEqual((hit, pending, data, look_gen),
                             (1, 0, 0x4242, generation))

        self.simulate(testbench)

    def test_level_tracks_only_live_definitions(self):
        async def testbench(ctx):
            slot0, gen0 = await self._allocate(ctx, 0)
            slot1, gen1 = await self._allocate(ctx, 1)
            self.assertEqual(ctx.get(self.dut.level), 2)

            await self._kill(ctx, slot0, gen0)
            self.assertEqual(ctx.get(self.dut.level), 1)
            self.assertEqual(ctx.get(self.dut.empty), 0)

            # Reuse the freed slot; level stays bounded by the configured depth.
            slot2, gen2 = await self._allocate(ctx, 2)
            self.assertEqual(ctx.get(self.dut.level), 2)
            self.assertLessEqual(ctx.get(self.dut.level), self.dut.depth)
            await self._kill(ctx, slot1, gen1)
            await self._kill(ctx, slot2, gen2)
            self.assertEqual(ctx.get(self.dut.level), 0)
            self.assertEqual(ctx.get(self.dut.empty), 1)

        self.simulate(testbench)


class ScoreboardConfigTestCase(unittest.TestCase):
    def test_invalid_parameters(self):
        with self.assertRaises(ValueError):
            Scoreboard(locations=4, depth=0)
        with self.assertRaises(ValueError):
            Scoreboard(locations=0, depth=4)
        with self.assertRaises(ValueError):
            Scoreboard(locations=4, depth=4, gen_width=0)

    def test_single_slot_configuration_elaborates(self):
        from amaranth.back import rtlil

        dut = Scoreboard(locations=1, depth=1, gen_width=2)
        rtlil.convert(dut, name="top")


if __name__ == "__main__":
    unittest.main()
