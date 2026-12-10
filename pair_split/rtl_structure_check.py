"""Structural checks on the generated SystemVerilog (no HDL simulator here).

pyverilog's grammar predates SystemVerilog (always_ff/logic), so the emitted
module is checked with targeted textual assertions that capture the synthesis
contract: one shared storage array, only edge-triggered sequential blocks, no
latch inference, and the full expected port surface.
"""

import re
import sys


TARGET = 'PairSplitFifo'


def extract_module(text, name):
  start = text.index(f'module {name}')
  end = text.index('endmodule', start)
  return text[start:end]


def main(path):
  text = open(path).read()
  body = extract_module(text, TARGET)

  declared = set(re.findall(r'^\s*(?:input|output)\s+logic\s+(?:\[[^\]]+\]\s+)?(\w+)',
                            body, re.M))
  expected = {
    'IFC_CLK', 'IFC_RST_N', 'IFC_FLUSH', 'IFC_WUP', 'IFC_WDATA',
    'IFC_LUP', 'IFC_RUP', 'IFC_LDOUT', 'IFC_RDOUT', 'IFC_LVALID',
    'IFC_RVALID', 'IFC_WFULL', 'IFC_WSPACE', 'IFC_TRUNC',
  }
  assert declared == expected, f'port mismatch: {declared ^ expected}'

  # One and only one memory array (shared pair storage, no duplicated banks).
  mem_decl = re.findall(r'logic\s+\[[^\]]+\]\s+(\w+)\s*\[\d+\]\s*;', body)
  assert mem_decl == ['mem'], f'expected single mem array, got {mem_decl}'
  assert body.count('mem[') >= 3, 'mem must back both outputs and the write'

  # Sequential logic is exclusively edge-triggered; no level-sensitive block
  # that could infer a latch, and no explicit latch construct.
  assert 'always_latch' not in body
  assert not re.search(r'always\s*@\s*\([^)]*\b(?!posedge|negedge)\w', body), (
    'found a level-sensitive always block (latch risk)')
  ff_blocks = len(re.findall(r'always_ff\s*@\(posedge', body))
  assert ff_blocks == 2, f'expected two always_ff blocks, got {ff_blocks}'

  # Outputs that must stay stable while a side is stalled are continuous
  # assigns driven straight from registers/array, never latched.
  for signal in ('IFC_LVALID', 'IFC_RVALID', 'IFC_WSPACE', 'IFC_WFULL',
                 'IFC_LDOUT', 'IFC_RDOUT'):
    assert re.search(rf'assign\s+{signal}\s*=', body), f'{signal} not an assign'

  # TRUNC is the only registered control flag and is assigned in every seq
  # branch (reset / flush / normal), so it cannot infer a latch.
  assert body.count('IFC_TRUNC <=' ) >= 3

  print(f'PASS structural checks on {path}')
  print(f'  ports={len(declared)} single_storage={mem_decl} '
        f'always_ff={ff_blocks} latch_free=True')


if __name__ == '__main__':
  main(sys.argv[1] if len(sys.argv) > 1 else 'pair_split/pair_split_fifo.sv')
