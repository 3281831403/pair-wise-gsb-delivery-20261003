/* Machine-generated using Migen */
module mmap_windows(
	output reg source_valid,
	input source_ready,
	output reg [31:0] source_payload_data,
	output reg [5:0] source_payload_len,
	output reg [3:0] source_payload_width,
	output reg [7:0] source_payload_mask,
	output reg [9:0] source_payload_clk_div,
	input sink_valid,
	output reg sink_ready,
	input [31:0] sink_payload_data,
	input [29:0] bus_adr,
	input [31:0] bus_dat_w,
	output reg [31:0] bus_dat_r,
	input [3:0] bus_sel,
	input bus_cyc,
	input bus_stb,
	output reg bus_ack,
	input bus_we,
	output reg bus_err,
	output reg [1:0] cs,
	input sys_clk,
	input sys_rst
);

reg request;
reg burst_cs = 1'd0;
reg [29:0] burst_adr = 30'd0;
reg [29:0] burst_local = 30'd0;
reg wait_1;
wire done;
reg [8:0] count = 9'd256;
reg burst_window = 1'd0;
reg [1:0] active_cs = 2'd0;
reg win_hit;
reg win_index;
reg [29:0] win_local;
reg [1:0] win_cs;
reg [9:0] storage = 10'd0;
reg [7:0] spi_dummy_bits;
reg [5:0] spi_dummy_len;
reg [5:0] dummy_max;
reg [31:0] dummy = 32'd57005;
reg [7:0] read_opcode;
reg [3:0] read_cmd_width;
reg [3:0] read_addr_width;
reg [5:0] read_addr_bits;
reg [3:0] read_bus_width;
reg [7:0] read_cmd_mask;
reg [7:0] read_addr_mask;
reg [1:0] byte_count = 2'd0;
reg [3:0] state = 4'd0;
reg [3:0] next_state;
reg [9:0] source_payload_clk_div_next_value0;
reg source_payload_clk_div_next_value_ce0;
reg burst_cs_next_value1;
reg burst_cs_next_value_ce1;
reg [1:0] byte_count_next_value2;
reg byte_count_next_value_ce2;
reg [29:0] burst_local_next_value3;
reg burst_local_next_value_ce3;
reg [1:0] active_cs_next_value4;
reg active_cs_next_value_ce4;
reg burst_window_next_value5;
reg burst_window_next_value_ce5;
reg [29:0] burst_adr_next_value6;
reg burst_adr_next_value_ce6;

// synthesis translate_off
reg dummy_s;
initial dummy_s <= 1'd0;
// synthesis translate_on


// synthesis translate_off
reg dummy_d;
// synthesis translate_on
always @(*) begin
	win_hit <= 1'd0;
	win_index <= 1'd0;
	win_local <= 30'd0;
	win_cs <= 2'd0;
	win_hit <= 1'd0;
	win_local <= bus_adr;
	win_cs <= 1'd1;
	win_index <= 1'd0;
	if (((bus_adr >= 1'd0) & (bus_adr < 5'd16))) begin
		win_hit <= 1'd1;
		win_index <= 1'd0;
		win_local <= (bus_adr - 1'd0);
		win_cs <= 1'd1;
	end
	if (((bus_adr >= 5'd16) & (bus_adr < 6'd32))) begin
		win_hit <= 1'd1;
		win_index <= 1'd1;
		win_local <= (bus_adr - 5'd16);
		win_cs <= 2'd2;
	end
// synthesis translate_off
	dummy_d <= dummy_s;
// synthesis translate_on
end

// synthesis translate_off
reg dummy_d_1;
// synthesis translate_on
always @(*) begin
	dummy_max <= 6'd0;
	case (burst_window)
		1'd0: begin
			dummy_max <= 6'd63;
		end
		1'd1: begin
			dummy_max <= 6'd63;
		end
		default: begin
			dummy_max <= 6'd63;
		end
	endcase
// synthesis translate_off
	dummy_d_1 <= dummy_s;
// synthesis translate_on
end

// synthesis translate_off
reg dummy_d_2;
// synthesis translate_on
always @(*) begin
	spi_dummy_len <= 6'd0;
	if ((spi_dummy_bits > dummy_max)) begin
		spi_dummy_len <= dummy_max;
	end else begin
		spi_dummy_len <= spi_dummy_bits;
	end
// synthesis translate_off
	dummy_d_2 <= dummy_s;
// synthesis translate_on
end

// synthesis translate_off
reg dummy_d_3;
// synthesis translate_on
always @(*) begin
	spi_dummy_bits <= 8'd0;
	case (burst_window)
		1'd0: begin
			spi_dummy_bits <= 8'd0;
		end
		1'd1: begin
			spi_dummy_bits <= 8'd0;
		end
		default: begin
			spi_dummy_bits <= 8'd0;
		end
	endcase
// synthesis translate_off
	dummy_d_3 <= dummy_s;
// synthesis translate_on
end

// synthesis translate_off
reg dummy_d_4;
// synthesis translate_on
always @(*) begin
	read_opcode <= 8'd0;
	case (burst_window)
		1'd0: begin
			read_opcode <= 2'd3;
		end
		1'd1: begin
			read_opcode <= 2'd3;
		end
		default: begin
			read_opcode <= 1'd0;
		end
	endcase
// synthesis translate_off
	dummy_d_4 <= dummy_s;
// synthesis translate_on
end

// synthesis translate_off
reg dummy_d_5;
// synthesis translate_on
always @(*) begin
	read_cmd_width <= 4'd0;
	case (burst_window)
		1'd0: begin
			read_cmd_width <= 1'd1;
		end
		1'd1: begin
			read_cmd_width <= 1'd1;
		end
		default: begin
			read_cmd_width <= 1'd0;
		end
	endcase
// synthesis translate_off
	dummy_d_5 <= dummy_s;
// synthesis translate_on
end

// synthesis translate_off
reg dummy_d_6;
// synthesis translate_on
always @(*) begin
	read_addr_width <= 4'd0;
	case (burst_window)
		1'd0: begin
			read_addr_width <= 1'd1;
		end
		1'd1: begin
			read_addr_width <= 1'd1;
		end
		default: begin
			read_addr_width <= 1'd0;
		end
	endcase
// synthesis translate_off
	dummy_d_6 <= dummy_s;
// synthesis translate_on
end

// synthesis translate_off
reg dummy_d_7;
// synthesis translate_on
always @(*) begin
	read_addr_bits <= 6'd0;
	case (burst_window)
		1'd0: begin
			read_addr_bits <= 5'd24;
		end
		1'd1: begin
			read_addr_bits <= 5'd24;
		end
		default: begin
			read_addr_bits <= 1'd0;
		end
	endcase
// synthesis translate_off
	dummy_d_7 <= dummy_s;
// synthesis translate_on
end

// synthesis translate_off
reg dummy_d_8;
// synthesis translate_on
always @(*) begin
	read_bus_width <= 4'd0;
	case (burst_window)
		1'd0: begin
			read_bus_width <= 1'd1;
		end
		1'd1: begin
			read_bus_width <= 1'd1;
		end
		default: begin
			read_bus_width <= 1'd0;
		end
	endcase
// synthesis translate_off
	dummy_d_8 <= dummy_s;
// synthesis translate_on
end

// synthesis translate_off
reg dummy_d_9;
// synthesis translate_on
always @(*) begin
	read_cmd_mask <= 8'd0;
	case (burst_window)
		1'd0: begin
			read_cmd_mask <= 1'd1;
		end
		1'd1: begin
			read_cmd_mask <= 1'd1;
		end
		default: begin
			read_cmd_mask <= 1'd0;
		end
	endcase
// synthesis translate_off
	dummy_d_9 <= dummy_s;
// synthesis translate_on
end

// synthesis translate_off
reg dummy_d_10;
// synthesis translate_on
always @(*) begin
	read_addr_mask <= 8'd0;
	case (burst_window)
		1'd0: begin
			read_addr_mask <= 1'd1;
		end
		1'd1: begin
			read_addr_mask <= 1'd1;
		end
		default: begin
			read_addr_mask <= 1'd0;
		end
	endcase
// synthesis translate_off
	dummy_d_10 <= dummy_s;
// synthesis translate_on
end

// synthesis translate_off
reg dummy_d_11;
// synthesis translate_on
always @(*) begin
	cs <= 2'd0;
	if (request) begin
		cs <= active_cs;
	end
// synthesis translate_off
	dummy_d_11 <= dummy_s;
// synthesis translate_on
end
assign done = (count == 1'd0);

// synthesis translate_off
reg dummy_d_12;
// synthesis translate_on
always @(*) begin
	source_valid <= 1'd0;
	source_payload_data <= 32'd0;
	source_payload_len <= 6'd0;
	source_payload_width <= 4'd0;
	source_payload_mask <= 8'd0;
	sink_ready <= 1'd0;
	bus_dat_r <= 32'd0;
	bus_ack <= 1'd0;
	bus_err <= 1'd0;
	request <= 1'd0;
	wait_1 <= 1'd0;
	next_state <= 4'd0;
	source_payload_clk_div_next_value0 <= 10'd0;
	source_payload_clk_div_next_value_ce0 <= 1'd0;
	burst_cs_next_value1 <= 1'd0;
	burst_cs_next_value_ce1 <= 1'd0;
	byte_count_next_value2 <= 2'd0;
	byte_count_next_value_ce2 <= 1'd0;
	burst_local_next_value3 <= 30'd0;
	burst_local_next_value_ce3 <= 1'd0;
	active_cs_next_value4 <= 2'd0;
	active_cs_next_value_ce4 <= 1'd0;
	burst_window_next_value5 <= 1'd0;
	burst_window_next_value_ce5 <= 1'd0;
	burst_adr_next_value6 <= 30'd0;
	burst_adr_next_value_ce6 <= 1'd0;
	next_state <= state;
	case (state)
		1'd1: begin
			request <= 1'd1;
			source_valid <= 1'd1;
			source_payload_data <= read_opcode;
			source_payload_len <= 4'd8;
			source_payload_width <= read_cmd_width;
			source_payload_mask <= read_cmd_mask;
			burst_adr_next_value6 <= bus_adr;
			burst_adr_next_value_ce6 <= 1'd1;
			if (source_ready) begin
				next_state <= 2'd2;
			end
		end
		2'd2: begin
			request <= 1'd1;
			sink_ready <= 1'd1;
			if (sink_valid) begin
				next_state <= 2'd3;
			end
		end
		2'd3: begin
			request <= 1'd1;
			source_valid <= 1'd1;
			source_payload_width <= read_addr_width;
			source_payload_mask <= read_addr_mask;
			source_payload_data <= {burst_local, byte_count};
			source_payload_len <= read_addr_bits;
			burst_cs_next_value1 <= 1'd1;
			burst_cs_next_value_ce1 <= 1'd1;
			burst_adr_next_value6 <= bus_adr;
			burst_adr_next_value_ce6 <= 1'd1;
			if (source_ready) begin
				next_state <= 3'd4;
			end
		end
		3'd4: begin
			request <= 1'd1;
			sink_ready <= 1'd1;
			if (sink_valid) begin
				if ((spi_dummy_bits == 1'd0)) begin
					next_state <= 3'd7;
				end else begin
					next_state <= 3'd5;
				end
			end
		end
		3'd5: begin
			request <= 1'd1;
			source_valid <= 1'd1;
			source_payload_width <= read_addr_width;
			source_payload_mask <= 1'd0;
			source_payload_data <= dummy;
			source_payload_len <= spi_dummy_len;
			if (source_ready) begin
				next_state <= 3'd6;
			end
		end
		3'd6: begin
			request <= 1'd1;
			sink_ready <= 1'd1;
			if (sink_valid) begin
				next_state <= 3'd7;
			end
		end
		3'd7: begin
			request <= 1'd1;
			source_valid <= 1'd1;
			source_payload_width <= read_bus_width;
			source_payload_len <= 6'd32;
			source_payload_mask <= 1'd0;
			if (source_ready) begin
				next_state <= 4'd8;
			end
		end
		4'd8: begin
			request <= 1'd1;
			sink_ready <= 1'd1;
			bus_dat_r <= sink_payload_data;
			if (sink_valid) begin
				bus_ack <= 1'd1;
				burst_adr_next_value6 <= (burst_adr + 1'd1);
				burst_adr_next_value_ce6 <= 1'd1;
				next_state <= 1'd0;
			end
		end
		default: begin
			wait_1 <= 1'd1;
			source_payload_clk_div_next_value0 <= storage;
			source_payload_clk_div_next_value_ce0 <= 1'd1;
			burst_cs_next_value1 <= (burst_cs & (~done));
			burst_cs_next_value_ce1 <= 1'd1;
			request <= burst_cs;
			if ((bus_cyc & bus_stb)) begin
				byte_count_next_value2 <= 1'd0;
				byte_count_next_value_ce2 <= 1'd1;
				if ((~bus_we)) begin
					if (win_hit) begin
						if ((((burst_cs & (bus_adr == burst_adr)) & (win_index == burst_window)) & (~1'd0))) begin
							next_state <= 3'd7;
						end else begin
							request <= 1'd0;
							burst_local_next_value3 <= win_local;
							burst_local_next_value_ce3 <= 1'd1;
							active_cs_next_value4 <= win_cs;
							active_cs_next_value_ce4 <= 1'd1;
							burst_window_next_value5 <= win_index;
							burst_window_next_value_ce5 <= 1'd1;
							next_state <= 1'd1;
						end
					end else begin
						request <= 1'd0;
						bus_err <= 1'd1;
						burst_cs_next_value1 <= 1'd0;
						burst_cs_next_value_ce1 <= 1'd1;
					end
				end
			end
			if (((bus_cyc & bus_stb) & bus_we)) begin
				bus_err <= 1'd1;
			end
		end
	endcase
// synthesis translate_off
	dummy_d_12 <= dummy_s;
// synthesis translate_on
end

always @(posedge sys_clk) begin
	if (wait_1) begin
		if ((~done)) begin
			count <= (count - 1'd1);
		end
	end else begin
		count <= 9'd256;
	end
	state <= next_state;
	if (source_payload_clk_div_next_value_ce0) begin
		source_payload_clk_div <= source_payload_clk_div_next_value0;
	end
	if (burst_cs_next_value_ce1) begin
		burst_cs <= burst_cs_next_value1;
	end
	if (byte_count_next_value_ce2) begin
		byte_count <= byte_count_next_value2;
	end
	if (burst_local_next_value_ce3) begin
		burst_local <= burst_local_next_value3;
	end
	if (active_cs_next_value_ce4) begin
		active_cs <= active_cs_next_value4;
	end
	if (burst_window_next_value_ce5) begin
		burst_window <= burst_window_next_value5;
	end
	if (burst_adr_next_value_ce6) begin
		burst_adr <= burst_adr_next_value6;
	end
	if (sys_rst) begin
		source_payload_clk_div <= 10'd0;
		burst_cs <= 1'd0;
		count <= 9'd256;
		burst_window <= 1'd0;
		state <= 4'd0;
	end
end

endmodule
