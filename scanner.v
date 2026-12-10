`default_nettype none

`define STRINGIFY(x) `"x`"
`define ASSERT(__condition) \
    if (!(__condition)) begin \
        $fatal(1, "Assertion failed: %s", `STRINGIFY(__condition)); \
    end

module ThreeStateScannerModule(
    input wire clk,
    output wire[2:0] debug_state,
    input wire enable,
    output reg fault,
    output reg fault_active,
    output wire[2:0] probe_select,
    output reg[3:0] record_epoch,
    output reg[1:0] record_group,
    output reg record_status,
    output reg record_valid,
    output reg recovered,
    output wire recovering,
    input wire[3:0] response_epoch,
    input wire[1:0] response_group,
    input wire response_valid,
    input wire rst,
    output reg[3:0] sample_epoch,
    output reg[1:0] sample_group,
    input wire sample_ready,
    output reg sample_valid,
    output reg stale_response,
    input wire state_load,
    input wire[2:0] state_snapshot,
    output wire state_valid);
reg[3:0] epoch;
reg[1:0] fsm;
reg recovery_phase;
reg[2:0] state;
wire w_0;
wire w_1;
wire w_10;
wire w_11;
wire w_12;
wire[2:0] w_2;
wire[1:0] w_3;
wire[1:0] w_4;
wire w_5;
wire w_6;
wire w_7;
wire w_8;
wire w_9;
reg[3:0] waiting_epoch;
reg[1:0] waiting_group;

assign w_0 = (state == 3'h1) | (state == 3'h2) | (state == 3'h4);
assign w_1 = (state_snapshot == 3'h1) | (state_snapshot == 3'h2) | (state_snapshot == 3'h4);
assign w_2 = (state == 3'h1) ? 3'h2 : ((state == 3'h2) ? 3'h4 : 3'h1);
assign w_3 = (state == 3'h1) ? 2'h0 : ((state == 3'h2) ? 2'h1 : 2'h2);
assign w_4 = (state == 3'h1) ? 2'h1 : ((state == 3'h2) ? 2'h2 : 2'h0);
assign w_5 = fsm == 2'h0;
assign w_6 = fsm == 2'h1;
assign w_7 = fsm == 2'h2;
assign w_8 = fsm == 2'h3;
assign w_9 = response_valid & (response_epoch == sample_epoch) & (response_group == sample_group);
assign w_10 = response_valid & (response_epoch == waiting_epoch) & (response_group == waiting_group);
assign w_11 = (w_6 & sample_ready & w_9) | (w_7 & w_10);
assign w_12 = response_valid & ~w_11;
assign probe_select = (w_0 & enable & ~w_8) ? state : 3'h0;
assign debug_state = state;
assign state_valid = w_0;
assign recovering = w_8;
always @(posedge clk) begin
    fault <= 'h0;
    recovered <= 'h0;
    record_valid <= 'h0;
    stale_response <= w_12;
    if (rst) begin
        state <= 3'h1;
        epoch <= 4'h0;
        fsm <= 2'h0;
        recovery_phase <= 'h0;
        fault_active <= 'h0;
        sample_valid <= 'h0;
        sample_group <= 2'h0;
        sample_epoch <= 4'h0;
        waiting_group <= 2'h0;
        waiting_epoch <= 4'h0;
        record_group <= 2'h0;
        record_epoch <= 4'h0;
        record_status <= 'h0;
    end else begin
        if (state_load) begin
            if (w_1) begin
                if (w_6 | w_7) begin
                    epoch <= epoch + 4'h1;
                end
                if (w_6) begin
                    record_valid <= 'h1;
                    record_group <= sample_group;
                    record_epoch <= sample_epoch;
                    record_status <= 'h1;
                end else if (w_7) begin
                    record_valid <= 'h1;
                    record_group <= waiting_group;
                    record_epoch <= waiting_epoch;
                    record_status <= 'h1;
                end
                sample_valid <= 'h0;
                state <= state_snapshot;
                fsm <= 2'h0;
                recovery_phase <= 'h0;
                fault_active <= 'h0;
            end else begin
                if (~fault_active) begin
                    fault <= 'h1;
                    fault_active <= 'h1;
                    epoch <= epoch + 4'h1;
                end
                if (w_6) begin
                    record_valid <= 'h1;
                    record_group <= sample_group;
                    record_epoch <= sample_epoch;
                    record_status <= 'h1;
                end else if (w_7) begin
                    record_valid <= 'h1;
                    record_group <= waiting_group;
                    record_epoch <= waiting_epoch;
                    record_status <= 'h1;
                end
                sample_valid <= 'h0;
                state <= state_snapshot;
                fsm <= 2'h3;
                recovery_phase <= 'h0;
            end
        end else if (~w_0 & ~fault_active) begin
            fault <= 'h1;
            fault_active <= 'h1;
            epoch <= epoch + 4'h1;
            if (w_6) begin
                record_valid <= 'h1;
                record_group <= sample_group;
                record_epoch <= sample_epoch;
                record_status <= 'h1;
            end else if (w_7) begin
                record_valid <= 'h1;
                record_group <= waiting_group;
                record_epoch <= waiting_epoch;
                record_status <= 'h1;
            end
            sample_valid <= 'h0;
            fsm <= 2'h3;
            recovery_phase <= 'h0;
        end else if (w_8) begin
            if (recovery_phase) begin
                state <= 3'h1;
                fault_active <= 'h0;
                if (enable) begin
                    sample_valid <= 'h1;
                    sample_group <= 2'h0;
                    sample_epoch <= epoch;
                    fsm <= 2'h1;
                end else begin
                    fsm <= 2'h0;
                end
            end else begin
                state <= 3'h1;
                recovery_phase <= 'h1;
                recovered <= 'h1;
                fault_active <= 'h0;
            end
        end else if (w_5) begin
            if (enable) begin
                sample_valid <= 'h1;
                sample_group <= w_3;
                sample_epoch <= epoch;
                fsm <= 2'h1;
            end
        end else if (w_6) begin
            if (sample_ready) begin
                if (w_9) begin
                    sample_valid <= 'h0;
                    record_valid <= 'h1;
                    record_group <= sample_group;
                    record_epoch <= sample_epoch;
                    record_status <= 'h0;
                    state <= w_2;
                    if (enable) begin
                        sample_valid <= 'h1;
                        sample_group <= w_4;
                        sample_epoch <= epoch;
                        fsm <= 2'h1;
                    end else begin
                        fsm <= 2'h0;
                    end
                end else begin
                    sample_valid <= 'h0;
                    waiting_group <= sample_group;
                    waiting_epoch <= sample_epoch;
                    fsm <= 2'h2;
                end
            end
        end else if (w_7) begin
            if (w_10) begin
                record_valid <= 'h1;
                record_group <= waiting_group;
                record_epoch <= waiting_epoch;
                record_status <= 'h0;
                state <= w_2;
                if (enable) begin
                    sample_valid <= 'h1;
                    sample_group <= w_4;
                    sample_epoch <= epoch;
                    fsm <= 2'h1;
                end else begin
                    fsm <= 2'h0;
                end
            end
        end
    end
end
endmodule
