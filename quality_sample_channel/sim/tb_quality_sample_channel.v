`timescale 1ns/1ps

module tb_quality_sample_channel;

    localparam integer DATA_WIDTH = 32;
    localparam integer ID_WIDTH   = 8;
    localparam integer SLOT_COUNT = 2;
    localparam integer COUNT_WIDTH = $clog2(SLOT_COUNT + 1);

    reg clk = 1'b0;
    always #5 clk = ~clk;

    reg rst_n = 1'b0;

    reg                   sample_valid = 1'b0;
    wire                  sample_ready;
    reg  [DATA_WIDTH-1:0] sample_data = {DATA_WIDTH{1'b0}};
    wire                  accept_valid;
    wire [ID_WIDTH-1:0]   accept_id;

    reg                   grant_valid = 1'b0;
    reg  [ID_WIDTH-1:0]   grant_id = {ID_WIDTH{1'b0}};
    reg                   grant_ok = 1'b1;

    reg                   cancel_valid = 1'b0;
    reg  [ID_WIDTH-1:0]   cancel_id = {ID_WIDTH{1'b0}};

    wire                  result_valid;
    reg                   result_ready = 1'b0;
    wire [DATA_WIDTH-1:0] result_data;
    wire [ID_WIDTH-1:0]   result_id;

    wire                  published_valid;
    wire [ID_WIDTH-1:0]   published_id;
    wire                  completed_valid;
    wire [ID_WIDTH-1:0]   completed_id;
    wire                  canceled_valid;
    wire [ID_WIDTH-1:0]   canceled_id;
    wire                  rejected_valid;
    wire [ID_WIDTH-1:0]   rejected_id;

    wire [COUNT_WIDTH-1:0] occupied_count;
    wire                   capacity_full;

    integer errors = 0;
    integer cycle_count = 0;

    always @(posedge clk)
        cycle_count <= cycle_count + 1;

    quality_sample_channel #(
        .DATA_WIDTH(DATA_WIDTH),
        .ID_WIDTH(ID_WIDTH),
        .SLOT_COUNT(SLOT_COUNT)
    ) dut (
        .clk(clk),
        .rst_n(rst_n),
        .sample_valid(sample_valid),
        .sample_ready(sample_ready),
        .sample_data(sample_data),
        .accept_valid(accept_valid),
        .accept_id(accept_id),
        .grant_valid(grant_valid),
        .grant_id(grant_id),
        .grant_ok(grant_ok),
        .cancel_valid(cancel_valid),
        .cancel_id(cancel_id),
        .result_valid(result_valid),
        .result_ready(result_ready),
        .result_data(result_data),
        .result_id(result_id),
        .published_valid(published_valid),
        .published_id(published_id),
        .completed_valid(completed_valid),
        .completed_id(completed_id),
        .canceled_valid(canceled_valid),
        .canceled_id(canceled_id),
        .rejected_valid(rejected_valid),
        .rejected_id(rejected_id),
        .occupied_count(occupied_count),
        .capacity_full(capacity_full)
    );

    task automatic check;
        input        condition;
        input [511:0] message;
        begin
            if (condition !== 1'b1) begin
                $display("ERROR: %0s [cycle=%0d]", message, cycle_count);
                errors = errors + 1;
            end else begin
                $display("PASS: %0s", message);
            end
        end
    endtask

    task automatic do_reset;
        begin
            rst_n = 1'b0;
            sample_valid = 1'b0;
            sample_data = {DATA_WIDTH{1'b0}};
            grant_valid = 1'b0;
            grant_id = {ID_WIDTH{1'b0}};
            grant_ok = 1'b1;
            cancel_valid = 1'b0;
            cancel_id = {ID_WIDTH{1'b0}};
            result_ready = 1'b0;
            repeat (3) @(posedge clk);
            @(negedge clk);
            rst_n = 1'b1;
            repeat (2) @(posedge clk);
            #1;
        end
    endtask

    task automatic send_sample;
        input  [DATA_WIDTH-1:0] data;
        output [ID_WIDTH-1:0]   id;
        begin
            @(negedge clk);
            sample_valid = 1'b1;
            sample_data = data;
            @(posedge clk);
            #1;
            check(accept_valid === 1'b1, "sample accepted and token emitted");
            id = accept_id;
            sample_valid = 1'b0;
        end
    endtask

    task automatic send_grant;
        input [ID_WIDTH-1:0] id;
        input                ok;
        begin
            @(negedge clk);
            grant_valid = 1'b1;
            grant_id = id;
            grant_ok = ok;
            @(posedge clk);
            #1;
            grant_valid = 1'b0;
            grant_id = {ID_WIDTH{1'b0}};
            grant_ok = 1'b1;
        end
    endtask

    task automatic send_cancel;
        input [ID_WIDTH-1:0] id;
        begin
            @(negedge clk);
            cancel_valid = 1'b1;
            cancel_id = id;
            @(posedge clk);
            #1;
            cancel_valid = 1'b0;
            cancel_id = {ID_WIDTH{1'b0}};
        end
    endtask

    task automatic read_result;
        output [DATA_WIDTH-1:0] data;
        output [ID_WIDTH-1:0]   id;
        begin
            wait (result_valid === 1'b1);
            @(negedge clk);
            data = result_data;
            id = result_id;
            result_ready = 1'b1;
            @(posedge clk);
            #1;
            result_ready = 1'b0;
            check(completed_valid === 1'b1, "result retrieval completion pulse");
            check(completed_id === id, "completion token matches read result");
        end
    endtask

    initial begin
        reg [ID_WIDTH-1:0] id_a;
        reg [ID_WIDTH-1:0] id_b;
        reg [ID_WIDTH-1:0] id_c;
        reg [ID_WIDTH-1:0] id_old;
        reg [ID_WIDTH-1:0] id_new;
        reg [DATA_WIDTH-1:0] read_data;
        reg [ID_WIDTH-1:0] read_id;
        integer iteration;
        integer latency_start;

        // Main directed sequence.
        do_reset();
        send_sample(32'h1111_1111, id_a);
        send_sample(32'h2222_2222, id_b);
        check(id_a !== id_b, "two samples receive distinct tokens");
        check(occupied_count == 2'd2, "two samples occupy both slots");
        check(capacity_full === 1'b1, "capacity reports full");
        check(sample_ready === 1'b0, "input ready is low at capacity");

        @(negedge clk);
        sample_valid = 1'b1;
        sample_data = 32'h3333_3333;
        repeat (2) @(posedge clk);
        #1;
        check(sample_ready === 1'b0, "over-capacity sample receives backpressure");
        check(occupied_count == 2'd2, "backpressure does not grow state");
        sample_valid = 1'b0;

        @(negedge clk);
        latency_start = cycle_count;
        grant_valid = 1'b1;
        grant_id = id_a;
        grant_ok = 1'b1;
        @(posedge clk);
        #1;
        grant_valid = 1'b0;
        check((cycle_count - latency_start) <= 2, "approval to readable within two beats");
        check(published_valid === 1'b1, "first approval publishes first token");
        check(published_id === id_a, "published token is first acquisition");
        check(result_valid === 1'b1, "approved result is readable");
        check(result_data === 32'h1111_1111, "first result keeps its own payload");
        check(result_id === id_a, "result token is first acquisition");

        read_result(read_data, read_id);
        check(read_data === 32'h1111_1111, "read first payload");
        check(read_id === id_a, "read first token");
        check(result_valid === 1'b0, "no second result is falsely present");

        send_grant(id_b, 1'b1);
        check(result_valid === 1'b1, "second approved result is readable");
        check(result_data === 32'h2222_2222, "second result keeps its payload");
        check(result_id === id_b, "second result token matches");
        read_result(read_data, read_id);
        check(read_data === 32'h2222_2222, "read second payload");
        check(read_id === id_b, "read second token");
        check(occupied_count == 2'd0, "both slots are reclaimed");

        // Scenario 2: cancellation and grant on the same cycle.
        do_reset();
        send_sample(32'hC0FF_EE01, id_a);
        @(negedge clk);
        cancel_valid = 1'b1;
        cancel_id = id_a;
        grant_valid = 1'b1;
        grant_id = id_a;
        grant_ok = 1'b1;
        @(posedge clk);
        #1;
        cancel_valid = 1'b0;
        grant_valid = 1'b0;
        check(canceled_valid === 1'b1, "same-cycle cancellation is confirmed");
        check(canceled_id === id_a, "same-cycle cancellation token");
        check(published_valid === 1'b0, "same-cycle grant does not publish");
        check(result_valid === 1'b0, "same-cycle collision has no result false positive");
        check(occupied_count == 2'd0, "colliding transaction slot is reclaimed");
        repeat (3) @(posedge clk);
        #1;
        check(result_valid === 1'b0, "collision remains result-free later");
        check(canceled_valid === 1'b0, "cancel pulse is one cycle");

        // Scenario 3: early cancellation, late old grant, identical reacquisition.
        do_reset();
        send_sample(32'hDEAD_BEEF, id_old);
        send_cancel(id_old);
        check(canceled_valid === 1'b1, "early cancellation confirmed");
        check(canceled_id === id_old, "early cancellation token");
        check(occupied_count == 2'd0, "canceled sample releases slot");

        send_grant(id_old, 1'b1);
        check(published_valid === 1'b0, "late old grant after cancellation is ignored");
        check(result_valid === 1'b0, "late old grant creates no result");
        check(occupied_count == 2'd0, "stale grant does not allocate state");

        send_sample(32'hDEAD_BEEF, id_new);
        check(id_new !== id_old, "identical payload gets a new ownership token");
        check(occupied_count == 2'd1, "reacquired sample occupies one slot");

        send_grant(id_old, 1'b1);
        check(published_valid === 1'b0, "old permission cannot complete same-value record");
        check(result_valid === 1'b0, "old permission does not publish new record");
        check(occupied_count == 2'd1, "new record remains pending under its own token");

        send_grant(id_new, 1'b1);
        check(published_valid === 1'b1, "new token permission publishes reacquisition");
        check(published_id === id_new, "publication belongs to new token");
        check(result_data === 32'hDEAD_BEEF, "same payload is delivered");
        check(result_id === id_new, "delivered result uses new ownership");
        read_result(read_data, read_id);
        check(read_data === 32'hDEAD_BEEF, "identical payload read correctly");
        check(read_id === id_new, "read ownership is new record");

        // Scenario 4: pending candidates, stale cancellation, ordered stable queue.
        do_reset();
        send_sample(32'hA000_0001, id_a);
        send_sample(32'hB000_0002, id_b);
        send_cancel(id_a);
        check(canceled_id === id_a, "first candidate withdrawn");
        send_sample(32'hC000_0003, id_c);
        check(occupied_count == 2'd2, "replacement fills freed slot");

        send_grant(id_a, 1'b1);
        check(published_valid === 1'b0, "withdrawn first candidate's grant is stale");

        send_grant(id_b, 1'b1);
        check(result_valid === 1'b1, "valid surviving candidate B is published");
        check(result_data === 32'hB000_0002, "delivery selects passed candidate B");
        check(result_id === id_b, "delivery status token is B");

        repeat (2) @(posedge clk);
        #1;
        check(result_data === 32'hB000_0002, "unread published B remains stable");
        check(result_id === id_b, "unread published B token remains stable");

        send_grant(id_c, 1'b1);
        check(published_id === id_c, "later candidate C is queued");
        check(result_data === 32'hB000_0002, "later approval does not replace head B");
        check(result_id === id_b, "later candidate does not steal result port");

        repeat (3) @(posedge clk);
        #1;
        check(result_data === 32'hB000_0002, "B stays stable while C waits behind");
        check(result_id === id_b, "B token stays stable while C waits behind");

        read_result(read_data, read_id);
        check(read_data === 32'hB000_0002, "queue head B is retrieved first");
        check(read_id === id_b, "queue head B token retrieved");
        check(result_valid === 1'b1, "queued C becomes readable after B pop");
        check(result_data === 32'hC000_0003, "C payload appears in publication order");
        check(result_id === id_c, "C token appears after B retrieval");
        read_result(read_data, read_id);
        check(read_data === 32'hC000_0003, "C retrieved");
        check(read_id === id_c, "C token retrieved");
        check(occupied_count == 2'd0, "ordered queue drains completely");

        // Scenario 5: quality rejection also reclaims bounded state.
        do_reset();
        send_sample(32'hD00D_0001, id_a);
        send_grant(id_a, 1'b0);
        check(rejected_valid === 1'b1, "failed quality verdict is reported");
        check(rejected_id === id_a, "rejection token matches sample");
        check(result_valid === 1'b0, "rejected sample is not published");
        check(occupied_count == 2'd0, "rejected slot is reclaimed");
        check(sample_ready === 1'b1, "channel accepts again after rejection");

        // Scenario 6: repeated cancel / same-value resampling without reset.
        do_reset();
        for (iteration = 0; iteration < 32; iteration = iteration + 1) begin
            send_sample(32'h1234_5678, id_old);
            send_cancel(id_old);
            send_grant(id_old, 1'b1);
            check(occupied_count == 2'd0, "cancel/stale-grant loop keeps bounded occupancy");

            send_sample(32'h1234_5678, id_new);
            send_grant(id_old, 1'b1);
            send_grant(id_new, 1'b1);
            read_result(read_data, read_id);
            check(read_data === 32'h1234_5678, "repeated identical resample delivers value");
            check(read_id === id_new, "each resample has independent ownership");
            check(occupied_count == 2'd0, "repeated loop reclaims all state");
        end

        if (errors == 0) begin
            $display("QUALITY_SAMPLE_CHANNEL_TEST_PASS");
            $finish(0);
        end else begin
            $display("QUALITY_SAMPLE_CHANNEL_TEST_FAIL errors=%0d", errors);
            $finish(1);
        end
    end

    initial begin
        #500000;
        $display("ERROR: watchdog timeout");
        $finish(2);
    end

    // Boundary invariant monitor.
    always @(posedge clk) begin
        #1;
        if (rst_n && (occupied_count > SLOT_COUNT)) begin
            $display("ERROR: occupancy exceeds capacity");
            errors = errors + 1;
        end
        if (rst_n && result_valid && ((result_data === {DATA_WIDTH{1'bx}}) ||
                                      (result_id === {ID_WIDTH{1'bx}}))) begin
            $display("ERROR: published result contains unknown bits");
            errors = errors + 1;
        end
    end

endmodule
