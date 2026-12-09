{% extends "lib/tb_base.sv" %}

{% block seq %}
    {% sv_line_anchor %}
    logic [63:0] expected_cfg;
    logic [15:0] expected_count;

    ##1;
    cb.rst <= '0;
    ##3;

    assert(cb.hwif_out.cfg64.cfg.value == 64'hA5A5_5A5A_C3C3_3C3C)
        else $error("cfg64 reset value mismatch: %h", cb.hwif_out.cfg64.cfg.value);
    cpuif.assert_read('h20, 16'h0000, 16'h00FF);

    // Four full 16-bit segments arrive highest-address first.
    cpuif.write('h6, 16'hF0F0, 16'hFFFF);
    repeat(2) @cb;
    assert(cb.hwif_out.cfg64.cfg.value == 64'hA5A5_5A5A_C3C3_3C3C)
        else $error("high segment was published before group completion: %h", cb.hwif_out.cfg64.cfg.value);

    cpuif.write('h2, 16'h2222, 16'hFFFF);
    repeat(2) @cb;
    assert(cb.hwif_out.cfg64.cfg.value == 64'hA5A5_5A5A_C3C3_3C3C)
        else $error("partial group became visible at segment 1: %h", cb.hwif_out.cfg64.cfg.value);

    cpuif.write('h0, 16'h1111, 16'hFFFF);
    repeat(2) @cb;
    assert(cb.hwif_out.cfg64.cfg.value == 64'hA5A5_5A5A_C3C3_3C3C)
        else $error("partial group became visible at segment 0: %h", cb.hwif_out.cfg64.cfg.value);

    cpuif.write('h4, 16'h3333, 16'hFFFF);
    repeat(3) @cb;
    expected_cfg = 64'hF0F0_3333_2222_1111;
    assert(cb.hwif_out.cfg64.cfg.value == expected_cfg)
        else $error("out-of-order full group mismatch: got %h expected %h", cb.hwif_out.cfg64.cfg.value, expected_cfg);
    cpuif.assert_read('h0, 16'h1111);
    cpuif.assert_read('h2, 16'h2222);
    cpuif.assert_read('h4, 16'h3333);
    cpuif.assert_read('h6, 16'hF0F0);
    repeat(2) @cb;
    expected_count = 16'h0001;
    cpuif.assert_read('h20, expected_count, 16'h00FF);

    // Repeated segment writes replace the staged word and remain one group.
    cpuif.write('h6, 16'h0001, 16'hFFFF);
    cpuif.write('h6, 16'hBEEF, 16'hFFFF);
    cpuif.write('h0, 16'h1234, 16'hFFFF);
    cpuif.write('h4, 16'h5678, 16'hFFFF);
    cpuif.write('h2, 16'h9ABC, 16'hFFFF);
    repeat(3) @cb;
    expected_cfg = 64'hBEEF_5678_9ABC_1234;
    assert(cb.hwif_out.cfg64.cfg.value == expected_cfg)
        else $error("repeated-segment group mismatch: got %h expected %h",
            cb.hwif_out.cfg64.cfg.value, expected_cfg);
    repeat(2) @cb;
    expected_count = 16'h0002;
    cpuif.assert_read('h20, expected_count, 16'h00FF);

    // An intentional one-byte high-segment update commits independently and
    // preserves every unselected byte of the previous committed value.
    cpuif.write('h6, 16'h00CC, 16'h00FF);
    repeat(3) @cb;
    expected_cfg = 64'hBECC_5678_9ABC_1234;
    assert(cb.hwif_out.cfg64.cfg.value == expected_cfg)
        else $error("narrow low-byte high-segment update mismatch: got %h expected %h",
            cb.hwif_out.cfg64.cfg.value, expected_cfg);
    cpuif.assert_read('h6, 16'hBECC);
    repeat(2) @cb;
    expected_count = 16'h0003;
    cpuif.assert_read('h20, expected_count, 16'h00FF);

    cpuif.write('h6, 16'hDD00, 16'hFF00);
    repeat(3) @cb;
    expected_cfg = 64'hDDCC_5678_9ABC_1234;
    assert(cb.hwif_out.cfg64.cfg.value == expected_cfg)
        else $error("narrow high-byte high-segment update mismatch: got %h expected %h",
            cb.hwif_out.cfg64.cfg.value, expected_cfg);
    cpuif.assert_read('h6, 16'hDDCC);
    repeat(2) @cb;
    expected_count = 16'h0004;
    cpuif.assert_read('h20, expected_count, 16'h00FF);

    // Two groups targeting different fields of one 64-bit register commit as
    // one coherent field version after all four segments arrive out of order.
    cpuif.write('hE, 16'h1234, 16'hFFFF);
    repeat(2) @cb;
    assert(cb.hwif_out.fields64.hi.value == 32'h3333_4444)
        else $error("fields64 high field changed early: %h", cb.hwif_out.fields64.hi.value);
    assert(cb.hwif_out.fields64.lo.value == 32'h1111_2222)
        else $error("fields64 low field changed early: %h", cb.hwif_out.fields64.lo.value);

    cpuif.write('hC, 16'h5678, 16'hFFFF);
    cpuif.write('hA, 16'h9ABC, 16'hFFFF);
    cpuif.write('h8, 16'hDEF0, 16'hFFFF);
    repeat(3) @cb;
    assert(cb.hwif_out.fields64.hi.value == 32'h1234_5678)
        else $error("fields64 high field mismatch: %h", cb.hwif_out.fields64.hi.value);
    assert(cb.hwif_out.fields64.lo.value == 32'h9ABC_DEF0)
        else $error("fields64 low field mismatch: %h", cb.hwif_out.fields64.lo.value);

    // Two adjacent register groups remain isolated while their segments are
    // interleaved. Completing group A must not publish group B.
    cpuif.write('h16, 16'hAAAA, 16'hFFFF);
    cpuif.write('h1E, 16'hBBBB, 16'hFFFF);
    repeat(2) @cb;
    assert(cb.hwif_out.group_a.value.value == 64'h0101_0101_0202_0202)
        else $error("group_a published early: %h", cb.hwif_out.group_a.value.value);
    assert(cb.hwif_out.group_b.value.value == 64'h0303_0303_0404_0404)
        else $error("group_b published early: %h", cb.hwif_out.group_b.value.value);

    cpuif.write('h12, 16'h2222, 16'hFFFF);
    cpuif.write('h1A, 16'h4444, 16'hFFFF);
    cpuif.write('h10, 16'h1111, 16'hFFFF);
    cpuif.write('h18, 16'h3333, 16'hFFFF);
    cpuif.write('h14, 16'h3333, 16'hFFFF);
    repeat(3) @cb;
    assert(cb.hwif_out.group_a.value.value == 64'hAAAA_3333_2222_1111)
        else $error("group_a final mismatch: %h", cb.hwif_out.group_a.value.value);
    assert(cb.hwif_out.group_b.value.value == 64'h0303_0303_0404_0404)
        else $error("group_b was published by group A completion: %h", cb.hwif_out.group_b.value.value);

    cpuif.write('h1C, 16'h5555, 16'hFFFF);
    repeat(3) @cb;
    assert(cb.hwif_out.group_b.value.value == 64'hBBBB_5555_4444_3333)
        else $error("group_b final mismatch: %h", cb.hwif_out.group_b.value.value);
    assert(cb.hwif_out.group_a.value.value == 64'hAAAA_3333_2222_1111)
        else $error("group_a changed while completing group B: %h", cb.hwif_out.group_a.value.value);

    // The bounded per-register segment mask keeps each pending group to the
    // four-word configuration and does not merge adjacent register storage.
    cpuif.assert_read('h10, 16'h1111);
    cpuif.assert_read('h12, 16'h2222);
    cpuif.assert_read('h14, 16'h3333);
    cpuif.assert_read('h16, 16'hAAAA);
    cpuif.assert_read('h18, 16'h3333);
    cpuif.assert_read('h1A, 16'h4444);
    cpuif.assert_read('h1C, 16'h5555);
    cpuif.assert_read('h1E, 16'hBBBB);

{% endblock %}
