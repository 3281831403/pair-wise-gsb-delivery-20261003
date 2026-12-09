{% extends "lib/tb_base.sv" %}

{% block seq %}
    {% sv_line_anchor %}
    ##1;
    cb.rst <= '0;
    ##1;

    // Field bit positions inside r0
    `define SAT_INCR  (1<<16)
    `define SAT_DECR  (1<<17)
    `define WRAP_INCR (1<<18)
    `define WRAP_DECR (1<<19)
    `define DYN_INCR  (1<<20)
    `define DYN_DECR  (1<<21)
    `define UNS_INCR  (1<<22)
    `define UNS_DECR  (1<<23)

    //------------------------------------------------------------------
    // Signed saturating counter (sat), 4-bit range -8..7, reset 0
    //------------------------------------------------------------------
    cpuif.assert_read('h0, 'h0000_0000, 'h0000_000F);

    // cross zero going negative
    cpuif.write('h0, `SAT_DECR);
    cpuif.assert_read('h0, 'h0000_000F, 'h0000_000F); // -1
    assert(cb.hwif_out.r0.sat.decrthreshold == 0);

    // walk down to the minimum
    repeat(7) cpuif.write('h0, `SAT_DECR);
    cpuif.assert_read('h0, 'h0000_0008, 'h0000_000F); // -8
    assert(cb.hwif_out.r0.sat.decrthreshold == 1);

    // stay pinned at the minimum (multi-tick boundary attempt)
    repeat(4) cpuif.write('h0, `SAT_DECR);
    cpuif.assert_read('h0, 'h0000_0008, 'h0000_000F); // still -8

    // walk back up across zero
    repeat(8) cpuif.write('h0, `SAT_INCR);
    cpuif.assert_read('h0, 'h0000_0000, 'h0000_000F); // 0
    repeat(7) cpuif.write('h0, `SAT_INCR);
    cpuif.assert_read('h0, 'h0000_0007, 'h0000_000F); // +7
    assert(cb.hwif_out.r0.sat.incrthreshold == 1);

    // stay pinned at the maximum; no two's-complement flip to -8
    repeat(5) cpuif.write('h0, `SAT_INCR);
    cpuif.assert_read('h0, 'h0000_0007, 'h0000_000F); // still +7

    // software override to a negative value, then resume counting
    cpuif.write('h0, 32'h0000_000F); // sat = -1
    cpuif.assert_read('h0, 'h0000_000F, 'h0000_000F);
    cpuif.write('h0, `SAT_INCR);
    cpuif.assert_read('h0, 'h0000_0000, 'h0000_000F); // back to 0

    //------------------------------------------------------------------
    // Signed wrapping counter (wrap), two's-complement rollover
    //------------------------------------------------------------------
    cpuif.write('h0, `WRAP_DECR);
    cpuif.assert_read('h0, 'h0000_00F0, 'h0000_00F0); // wrap = -1
    assert(cb.hwif_out.r0.wrap.underflow == 0);

    repeat(7) cpuif.write('h0, `WRAP_DECR);
    cpuif.assert_read('h0, 'h0000_0080, 'h0000_00F0); // wrap = -8

    // decrement at minimum wraps to maximum; underflow pulses
    cpuif.write('h0, `WRAP_DECR);
    cpuif.assert_read('h0, 'h0000_0070, 'h0000_00F0); // wrap = +7

    // increment at maximum wraps to minimum; overflow pulses
    cpuif.write('h0, `WRAP_INCR);
    cpuif.assert_read('h0, 'h0000_0080, 'h0000_00F0); // wrap = -8

    //------------------------------------------------------------------
    // Signed dynamic-step counter (dyn), step up to 3 per tick
    //------------------------------------------------------------------
    cpuif.write('h0, (3 << 24)); // dynstep = 3
    repeat(2) cpuif.write('h0, `DYN_INCR);
    cpuif.assert_read('h0, 'h0000_0600, 'h0000_0F00); // 0 + 6 = 6

    repeat(3) cpuif.write('h0, `DYN_DECR);
    cpuif.assert_read('h0, 'h0000_0D00, 'h0000_0F00); // 6 - 9 = -3

    // cross zero within a single step
    cpuif.write('h0, (2 << 24)); // dynstep = 2
    cpuif.write('h0, `DYN_INCR);
    cpuif.assert_read('h0, 'h0000_0F00, 'h0000_0F00); // -3 + 2 = -1
    cpuif.write('h0, `DYN_INCR);
    cpuif.assert_read('h0, 'h0000_0100, 'h0000_0F00); // -1 + 2 = +1

    //------------------------------------------------------------------
    // Unsigned neighbor (uns) keeps its own 0..15 value range
    //------------------------------------------------------------------
    repeat(15) cpuif.write('h0, `UNS_INCR);
    cpuif.assert_read('h0, 'h0000_F000, 'h000F_F000); // 15
    cpuif.write('h0, `UNS_INCR);
    cpuif.assert_read('h0, 'h0000_F000, 'h000F_F000); // saturates at 15
    repeat(15) cpuif.write('h0, `UNS_DECR);
    cpuif.assert_read('h0, 'h0000_0000, 'h000F_F000); // 0
    cpuif.write('h0, `UNS_DECR);
    cpuif.assert_read('h0, 'h0000_0000, 'h000F_F000); // saturates at 0
{% endblock %}
