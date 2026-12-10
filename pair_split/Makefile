PYTHON ?= python
DEPTH ?= 8
WIDTH ?= 8

.PHONY: all replay structure sv vhd clean

all: replay structure

# Cycle-accurate software replay of the required scenarios + randomized stress.
replay:
	$(PYTHON) test_pair_split.py

# Structural assertions on the generated SystemVerilog (single storage, no latch).
structure: pair_split_fifo.sv
	$(PYTHON) rtl_structure_check.py pair_split_fifo.sv

# Generate the RTL (including the INIT_PROCESS replay entity) for both backends.
sv: pair_split_fifo.sv
vhdl: pair_split_fifo.vhd

pair_split_fifo.sv: pair_split_fifo.py pair_split_tb.py
	$(PYTHON) -m pyxhdl.generator --backend verilog \
	  --input_file pair_split_tb.py --entity PairSplitTest \
	  --output_file pair_split_fifo.sv --log_level WARNING

pair_split_fifo.vhd: pair_split_fifo.py pair_split_tb.py
	$(PYTHON) -m pyxhdl.generator --backend vhdl \
	  --input_file pair_split_tb.py --entity PairSplitTest \
	  --output_file pair_split_fifo.vhd --log_level WARNING

clean:
	rm -f pair_split_fifo.sv pair_split_fifo.vhd
