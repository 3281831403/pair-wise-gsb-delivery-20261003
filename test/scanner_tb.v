`timescale 1ns/1ps

module scanner_tb;
reg clk;
reg rst;
reg enable;
reg state_load;
reg [2:0] state_snapshot;
reg sample_ready;
reg response_valid;
reg [3:0] response_epoch;
reg [1:0] response_group;

wire [2:0] probe_select;
wire [2:0] debug_state;
wire state_valid;
wire fault;
wire fault_active;
wire recovering;
wire recovered;
wire sample_valid;
wire [1:0] sample_group;
wire [3:0] sample_epoch;
wire record_valid;
wire [1:0] record_group;
wire [3:0] record_epoch;
wire record_status;
wire stale_response;

ThreeStateScannerModule dut(
    .clk(clk),
    .rst(rst),
    .enable(enable),
    .state_load(state_load),
    .state_snapshot(state_snapshot),
    .sample_ready(sample_ready),
    .response_valid(response_valid),
    .response_epoch(response_epoch),
    .response_group(response_group),
    .probe_select(probe_select),
    .debug_state(debug_state),
    .state_valid(state_valid),
    .fault(fault),
    .fault_active(fault_active),
    .recovering(recovering),
    .recovered(recovered),
    .sample_valid(sample_valid),
    .sample_group(sample_group),
    .sample_epoch(sample_epoch),
    .record_valid(record_valid),
    .record_group(record_group),
    .record_epoch(record_epoch),
    .record_status(record_status),
    .stale_response(stale_response)
);

always #5 clk = ~clk;

integer errors;
integer pass;
integer sampleCount;
integer faultCount;

task fail;
    input [255:0] msg;
    begin
        $display("FAIL: %0s at t=%0t", msg, $time);
        errors = errors + 1;
    end
endtask

task check;
    input condition;
    input [255:0] msg;
    begin
        if (condition) begin
            pass = pass + 1;
        end else begin
            fail(msg);
        end
    end
endtask

task tick;
    begin
        @(posedge clk);
        #1;
    end
endtask

task do_reset;
    begin
        rst = 1;
        enable = 0;
        state_load = 0;
        state_snapshot = 3'b001;
        sample_ready = 0;
        response_valid = 0;
        response_epoch = 0;
        response_group = 0;
        tick();
        rst = 0;
        tick();
    end
endtask

task echo_response;
    begin
        sample_ready = 1;
        response_valid = 1;
        response_epoch = sample_epoch;
        response_group = sample_group;
    end
endtask

task clear_handshake;
    begin
        sample_ready = 0;
        response_valid = 0;
    end
endtask

initial begin
    clk = 0;
    errors = 0;
    pass = 0;
    sampleCount = 0;
    faultCount = 0;

    do_reset();

    // Normal scan, zero-latency handshake: one sample every clock, in order.
    enable = 1;
    tick();
    check(sample_valid && (sample_group == 0) && (probe_select == 3'b001),
          "normal: first sample is group 0");
    echo_response();
    tick();
    check(record_valid && (record_group == 0) && (record_status == 0),
          "normal: group 0 record");
    sampleCount = sampleCount + 1;
    check(sample_valid && (sample_group == 1) && (probe_select == 3'b010),
          "normal: next sample is group 1");
    echo_response();
    tick();
    check(record_valid && (record_group == 1), "normal: group 1 record");
    sampleCount = sampleCount + 1;
    check(sample_valid && (sample_group == 2) && (probe_select == 3'b100),
          "normal: next sample is group 2");
    echo_response();
    tick();
    check(record_valid && (record_group == 2), "normal: group 2 record");
    sampleCount = sampleCount + 1;
    check(sample_valid && (sample_group == 0) && (probe_select == 3'b001),
          "normal: wraps to group 0");
    echo_response();
    tick();
    check(record_valid && (record_group == 0), "normal: wrapped group record");
    sampleCount = sampleCount + 1;
    check(sample_valid && (sample_group == 1), "normal: group 1 after wrap");

    // Abort a published but not taken sample on the fault edge.
    state_load = 1;
    state_snapshot = 3'b011;
    tick();
    check(fault && !sample_valid, "fault edge must not publish a new sample");
    check(record_valid && record_status && (record_group == 1),
          "pending sample completes with its own group on fault");
    check(!state_valid && (probe_select == 3'b000), "illegal state output is safe");
    check(fault_active && recovering, "fault is latched and recovery started");
    faultCount = faultCount + 1;
    state_load = 0;
    clear_handshake();

    // Recovery is independent of enable and exposes entry explicitly.
    enable = 0;
    tick();
    check(recovered && recovering && (debug_state == 3'b001),
          "recovery entry is visible while enable is off");
    check(!fault_active, "fault active clears at entry");
    tick();
    check(!recovering && (debug_state == 3'b001), "recovery exits at fixed boundary");
    check(faultCount == 1, "one fault notification for one anomaly");

    // Fault release and enable asserted together: first sample has group 0.
    enable = 1;
    tick();
    check(sample_valid && (sample_group == 0) && (probe_select == 3'b001),
          "first post-recovery sample has group 0");
    check(sample_epoch == 4'd1, "new session has incremented epoch");

    // A stale response with the old epoch must not complete or corrupt the record.
    sample_ready = 1;
    response_valid = 1;
    response_epoch = 4'd0;
    response_group = 2'd0;
    tick();
    check(stale_response && !record_valid, "old response is rejected");
    response_epoch = sample_epoch;
    response_group = sample_group;
    sample_ready = 0;
    tick();
    check(record_valid && (record_group == 0) && (record_epoch == 4'd1),
          "matching response completes the new session");
    clear_handshake();
    tick();
    check((record_group == 0) && (record_epoch == 4'd1),
          "record keeps post-recovery epoch");
    check(sample_valid && (sample_group == 1), "scan continues after recovery");

    // A second independent illegal snapshot notifies again, and holding it
    // must not generate repeated notifications.
    state_load = 1;
    state_snapshot = 3'b000;
    tick();
    check(fault && (faultCount + 1 == 2), "second independent fault notifies again");
    check(!state_valid && (probe_select == 3'b000), "all-zero state is safe");
    faultCount = faultCount + 1;
    tick();
    tick();
    tick();
    check(!fault, "held illegal state does not re-notify");
    state_load = 0;
    clear_handshake();
    tick();
    check(recovered && (debug_state == 3'b001), "held fault eventually recovers");
    tick();
    check(!recovering, "held fault recovery boundary complete");

    // Normal snapshot injection resumes from the injected group.
    enable = 1;
    state_load = 1;
    state_snapshot = 3'b010;
    tick();
    state_load = 0;
    check(state_valid && (debug_state == 3'b010), "normal snapshot loaded");
    tick();
    check(sample_valid && (sample_group == 1), "normal snapshot resumes group 1");

    $display("RESULT samples=%0d faults=%0d pass=%0d errors=%0d final_fault_edge=%0d",
             sampleCount, faultCount, pass, errors, fault);
    if (errors == 0) begin
        $display("PASS");
    end
    $finish;
end

endmodule
