{% extends "lib/tb_base.sv" %}

{% block declarations %}
    logic write_receipt_event;
    logic [31:0] write_receipt_seq;
{% for record in exporter.write_receipt.records %}
    logic {{ record.name }}_valid;
    logic [31:0] {{ record.name }}_seq;
    logic [{{ record.width - 1 }}:0] {{ record.name }}_select_mask;
    logic [{{ record.width - 1 }}:0] {{ record.name }}_grant_mask;
    logic [{{ record.width - 1 }}:0] {{ record.name }}_deny_mask;
    logic [{{ record.width - 1 }}:0] {{ record.name }}_before_value;
    logic [{{ record.width - 1 }}:0] {{ record.name }}_after_value;
    logic [{{ record.width - 1 }}:0] {{ record.name }}_changed_mask;
{% endfor %}
{% endblock %}

{%- block dut_support %}
    {% sv_line_anchor %}

    task automatic dump_receipts(input string tag);
        $display("RECEIPT tag=%s time=%0t rd_data=%08h", tag, $time, dut.cpuif_rd_data);
        $display(
            "RECEIPT_LOW  valid=%0b seq=%0d select=%04b grant=%04b deny=%04b before=%04h after=%04h changed=%04b",
            dut.write_receipt_data_protected_low_valid,
            dut.write_receipt_data_protected_low_seq,
            dut.write_receipt_data_protected_low_select_mask,
            dut.write_receipt_data_protected_low_grant_mask,
            dut.write_receipt_data_protected_low_deny_mask,
            dut.write_receipt_data_protected_low_before_value,
            dut.write_receipt_data_protected_low_after_value,
            dut.write_receipt_data_protected_low_changed_mask
        );
        $display(
            "RECEIPT_HIGH valid=%0b seq=%0d select=%04b grant=%04b deny=%04b before=%04h after=%04h changed=%04b",
            dut.write_receipt_data_protected_high_valid,
            dut.write_receipt_data_protected_high_seq,
            dut.write_receipt_data_protected_high_select_mask,
            dut.write_receipt_data_protected_high_grant_mask,
            dut.write_receipt_data_protected_high_deny_mask,
            dut.write_receipt_data_protected_high_before_value,
            dut.write_receipt_data_protected_high_after_value,
            dut.write_receipt_data_protected_high_changed_mask
        );
    endtask

    initial begin : receipt_trace_log
        integer fd;
        forever begin
            @(posedge clk);
            if(!rst && dut.cpuif_wr_ack) begin
                #1;
                fd = $fopen("write_receipt_trace.log", "a");
                $fdisplay(fd, "WRITE time=%0t addr=%0h biten=%08h rd_data=%08h",
                          $time, dut.cpuif_addr, dut.cpuif_wr_biten, dut.cpuif_rd_data);
                $fdisplay(fd, "  LOW  seq=%0d sel=%04b grant=%04b deny=%04b before=%04h after=%04h changed=%04b",
                          dut.write_receipt_data_protected_low_seq,
                          dut.write_receipt_data_protected_low_select_mask,
                          dut.write_receipt_data_protected_low_grant_mask,
                          dut.write_receipt_data_protected_low_deny_mask,
                          dut.write_receipt_data_protected_low_before_value,
                          dut.write_receipt_data_protected_low_after_value,
                          dut.write_receipt_data_protected_low_changed_mask);
                $fdisplay(fd, "  HIGH seq=%0d sel=%04b grant=%04b deny=%04b before=%04h after=%04h changed=%04b",
                          dut.write_receipt_data_protected_high_seq,
                          dut.write_receipt_data_protected_high_select_mask,
                          dut.write_receipt_data_protected_high_grant_mask,
                          dut.write_receipt_data_protected_high_deny_mask,
                          dut.write_receipt_data_protected_high_before_value,
                          dut.write_receipt_data_protected_high_after_value,
                          dut.write_receipt_data_protected_high_changed_mask);
                $fclose(fd);
            end
        end
    end
{%- endblock %}

{% block seq %}
    {% sv_line_anchor %}
    ##1;
    cb.rst <= '0;
    ##2;

    cpuif.assert_read('h0, 32'h0000_0000);
    cpuif.assert_read('h4, 32'h0000_6ba5);
    cpuif.assert_read('h8, 32'h0000_0012);

    // First byte of the same 32-bit word: protected low nibble + open low nibble.
    // Group permission is off. The byte strobe selects both field classes.
    cpuif.write('h4, 32'h0000_0073, 4'b0001);
    ##2;
    dump_receipts("LOW_BYTE_PERMISSION_OFF");
    if(dut.write_receipt_data_protected_low_select_mask !== 4'b1111 ||
       dut.write_receipt_data_protected_low_grant_mask !== 4'b0000 ||
       dut.write_receipt_data_protected_low_deny_mask !== 4'b1111 ||
       dut.write_receipt_data_protected_low_before_value !== 4'hA ||
       dut.write_receipt_data_protected_low_after_value !== 4'hA ||
       dut.write_receipt_data_protected_low_changed_mask !== 4'h0) begin
        $fatal(1, "Low mixed-byte receipt mismatch");
    end
    cpuif.assert_read('h4, 32'h0000_6b7a);

    // Second byte of the same word. It must have its own retained receipt.
    cpuif.write('h5, 32'h0000_cd00, 4'b0010);
    ##2;
    dump_receipts("HIGH_BYTE_PERMISSION_OFF");
    if(dut.write_receipt_data_protected_high_select_mask !== 4'b1111 ||
       dut.write_receipt_data_protected_high_grant_mask !== 4'b0000 ||
       dut.write_receipt_data_protected_high_deny_mask !== 4'b1111 ||
       dut.write_receipt_data_protected_high_before_value !== 4'hB ||
       dut.write_receipt_data_protected_high_after_value !== 4'hB ||
       dut.write_receipt_data_protected_high_changed_mask !== 4'h0) begin
        $fatal(1, "High mixed-byte receipt mismatch");
    end

    // Both byte receipts remain independently inspectable after the second write.
    if(dut.write_receipt_data_protected_low_seq !== 32'd0 ||
       dut.write_receipt_data_protected_low_deny_mask !== 4'b1111 ||
       dut.write_receipt_data_protected_high_seq !== 32'd1 ||
       dut.write_receipt_data_protected_high_deny_mask !== 4'b1111) begin
        $fatal(1, "Two byte receipts were not retained independently");
    end
    cpuif.assert_read('h4, 32'h0000_cb7a);

    // A byte access containing only an ordinary field is unaffected by group lock.
    cpuif.write('h8, 32'h0000_0034, 4'b0001);
    ##2;
    cpuif.assert_read('h8, 32'h0000_0034);
    cpuif.assert_read('h4, 32'h0000_cb7a);
    if(dut.write_receipt_data_protected_low_seq !== 32'd0 ||
       dut.write_receipt_data_protected_high_seq !== 32'd1) begin
        $fatal(1, "Open-only write overwrote a controlled-field receipt");
    end

    // Empty byte selection has no state effect and does not create a field receipt.
    cpuif.write('h4, 32'hffff_ffff, 4'b0000);
    ##2;
    cpuif.assert_read('h4, 32'h0000_cb7a);
    if(dut.write_receipt_data_protected_low_seq !== 32'd0 ||
       dut.write_receipt_data_protected_high_seq !== 32'd1) begin
        $fatal(1, "Empty strobe updated a field receipt");
    end

    // Enable the group. The accepted write samples this boundary and captures results.
    cpuif.write('h0, 32'h0000_0001, 4'b1111);
    cpuif.write('h4, 32'h0000_0037, 4'b0001);
    ##2;
    dump_receipts("LOW_BYTE_PERMISSION_ON");
    if(dut.write_receipt_data_protected_low_select_mask !== 4'b1111 ||
       dut.write_receipt_data_protected_low_grant_mask !== 4'b1111 ||
       dut.write_receipt_data_protected_low_deny_mask !== 4'b0000 ||
       dut.write_receipt_data_protected_low_before_value !== 4'hA ||
       dut.write_receipt_data_protected_low_after_value !== 4'h7 ||
       dut.write_receipt_data_protected_low_changed_mask !== 4'hE) begin
        $fatal(1, "Enabled low receipt mismatch");
    end
    cpuif.assert_read('h4, 32'h0000_cb37);

    // Switch permission off immediately after acceptance. The accepted result must not flip.
    cpuif.write('h0, 32'h0000_0000, 4'b1111);
    ##2;
    cpuif.assert_read('h4, 32'h0000_cb37);
    if(dut.write_receipt_data_protected_low_grant_mask !== 4'b1111 ||
       dut.write_receipt_data_protected_low_after_value !== 4'h7) begin
        $fatal(1, "Accepted write changed after permission switched");
    end

    // The next request uses the newly sampled disabled boundary.
    cpuif.write('h4, 32'h0000_0092, 4'b0001);
    ##2;
    dump_receipts("LOW_BYTE_PERMISSION_OFF_AGAIN");
    if(dut.write_receipt_data_protected_low_grant_mask !== 4'b0000 ||
       dut.write_receipt_data_protected_low_deny_mask !== 4'b1111 ||
       dut.write_receipt_data_protected_low_before_value !== 4'h7 ||
       dut.write_receipt_data_protected_low_after_value !== 4'h7 ||
       dut.write_receipt_data_protected_low_changed_mask !== 4'h0) begin
        $fatal(1, "Re-disabled low receipt mismatch");
    end
    cpuif.assert_read('h4, 32'h0000_cb97);

    // Enable and write the second byte as well, checking its retained record updates.
    cpuif.write('h0, 32'h0000_0001, 4'b1111);
    cpuif.write('h5, 32'h0000_d000, 4'b0010);
    ##2;
    dump_receipts("HIGH_BYTE_PERMISSION_ON");
    if(dut.write_receipt_data_protected_high_grant_mask !== 4'b1111 ||
       dut.write_receipt_data_protected_high_deny_mask !== 4'b0000 ||
       dut.write_receipt_data_protected_high_before_value !== 4'hB ||
       dut.write_receipt_data_protected_high_after_value !== 4'h0 ||
       dut.write_receipt_data_protected_high_changed_mask !== 4'hB) begin
        $fatal(1, "Enabled high receipt mismatch");
    end
    cpuif.assert_read('h4, 32'h0000_d097);

    // Write zero to both nibbles of the selected mixed byte while permission is on.
    cpuif.write('h4, 32'h0000_0000, 4'b0001);
    ##2;
    dump_receipts("LOW_BYTE_ZERO_PERMISSION_ON");
    if(dut.write_receipt_data_protected_low_grant_mask !== 4'b1111 ||
       dut.write_receipt_data_protected_low_deny_mask !== 4'b0000 ||
       dut.write_receipt_data_protected_low_before_value !== 4'h7 ||
       dut.write_receipt_data_protected_low_after_value !== 4'h0 ||
       dut.write_receipt_data_protected_low_changed_mask !== 4'h7) begin
        $fatal(1, "Enabled write-zero receipt mismatch");
    end
    cpuif.assert_read('h4, 32'h0000_d000);

    cpuif.write('h0, 32'h0000_0000, 4'b1111);
    ##2;
    cpuif.assert_read('h4, 32'h0000_d000);
    dump_receipts("FINAL");
    $display("PARTIAL_WRITE_RECEIPT_TEST_OK");
{% endblock %}
